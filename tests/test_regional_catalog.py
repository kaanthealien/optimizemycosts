import json
import os
import threading
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.offer_catalog import OfferCatalog
from optimizemycosts.pricing.regional import RegionalCatalogPricing


def _offer(service="AmazonEC2", region="eu-central-1", price="0.1"):
    products = {
        "linux-sku": {
            "sku": "linux-sku",
            "productFamily": "Compute Instance",
            "attributes": {
                "instanceType": "m7i.large",
                "regionCode": region,
                "operatingSystem": "Linux",
                "tenancy": "Shared",
                "capacitystatus": "Used",
                "preInstalledSw": "NA",
                "operation": "RunInstances",
            },
        },
        "other-region": {
            "sku": "other-region",
            "productFamily": "Compute Instance",
            "attributes": {
                "instanceType": "m7i.large",
                "regionCode": "us-east-1" if region != "us-east-1" else "eu-west-1",
                "operatingSystem": "Linux",
                "tenancy": "Shared",
                "capacitystatus": "Used",
                "preInstalledSw": "NA",
                "operation": "RunInstances",
            },
        },
    }
    terms = {}
    for sku in products:
        terms[sku] = {
            f"{sku}.term": {
                "effectiveDate": "2026-01-01T00:00:00Z",
                "priceDimensions": {
                    f"{sku}.dimension": {
                        "unit": "Hrs",
                        "beginRange": "0",
                        "pricePerUnit": {"USD": price if sku == "linux-sku" else "0.9"},
                    }
                },
            }
        }
    return json.dumps({
        "offerCode": service,
        "publicationDate": "2026-01-02T00:00:00Z",
        "products": products,
        "terms": {"OnDemand": terms},
    }).encode()


class _Response:
    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        pass

    def iter_bytes(self):
        yield self.content


def _mock_offers(monkeypatch, calls):
    @contextmanager
    def stream(method, url, **kwargs):
        calls.append((method, url, kwargs))
        parts = url.split("/")
        yield _Response(_offer(service=parts[-4], region=parts[-2]))

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", stream)


def test_regional_fetch_routes_region_and_reuses_cache(monkeypatch, tmp_path):
    calls = []
    _mock_offers(monkeypatch, calls)
    pricing = RegionalCatalogPricing(region="eu-central-1", cache_dir=tmp_path)

    quote = pricing.on_demand_hourly_quote("m7i.large")
    assert quote is not None
    assert (quote.amount, quote.sku, quote.catalog_publication_date) == (
        0.1, "linux-sku", "2026-01-02T00:00:00Z"
    )
    assert quote.source == "AWS regional public Price List"
    assert pricing.on_demand_hourly_quote("m7i.large", "eu-west-1").amount == 0.1
    assert pricing.on_demand_hourly_quote("m7i.large").amount == 0.1
    assert [call[1] for call in calls] == [
        "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/eu-central-1/index.json",
        "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/eu-west-1/index.json",
    ]
    assert all(call[0] == "GET" and call[2]["follow_redirects"] is False for call in calls)
    assert pricing.pricing_errors == set()

    offline = RegionalCatalogPricing(region="eu-central-1", cache_dir=tmp_path, offline=True)
    assert offline.on_demand_hourly_quote("m7i.large").amount == 0.1
    assert len(calls) == 2


def test_regional_pricing_reuses_generic_offer_cache_offline(monkeypatch, tmp_path):
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        if url.endswith("/aws/index.json"):
            content = json.dumps({"offers": {"AmazonEC2": {"offerCode": "AmazonEC2"}}}).encode()
        elif url.endswith("/region_index.json"):
            content = json.dumps({"regions": {"eu-central-1": {"regionCode": "eu-central-1"}}}).encode()
        else:
            content = _offer()
        yield _Response(content)

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", stream)
    OfferCatalog(cache_dir=tmp_path).fetch("AmazonEC2", "eu-central-1")

    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline shared cache must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", unexpected_network)
    pricing = RegionalCatalogPricing(cache_dir=tmp_path, offline=True)
    quote = pricing.on_demand_hourly_quote("m7i.large")
    assert quote is not None
    assert (quote.sku, quote.amount, quote.catalog_publication_date) == (
        "linux-sku", 0.1, "2026-01-02T00:00:00Z"
    )
    assert pricing.pricing_errors == set()
    assert len(calls) == 3

    cache = tmp_path / "optimizemycosts" / "offer-catalog-v2" / "offers" / "AmazonEC2" / "eu-central-1.sqlite3"
    old = cache.stat().st_mtime - timedelta(days=2).total_seconds()
    os.utime(cache, (old, old))
    stale = RegionalCatalogPricing(cache_dir=tmp_path, offline=True)
    assert stale.on_demand_hourly_quote("m7i.large").amount == 0.1
    assert stale.pricing_errors == {"RegionalCatalogStale:AmazonEC2:eu-central-1"}

    @contextmanager
    def failed(*args, **kwargs):
        raise httpx.ConnectError("network down")
        yield

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", failed)
    refreshed = RegionalCatalogPricing(cache_dir=tmp_path)
    assert refreshed.on_demand_hourly_quote("m7i.large").amount == 0.1
    assert refreshed.pricing_errors == {
        "RegionalCatalogRefreshFailed:AmazonEC2:eu-central-1:ConnectError"
    }


def test_offline_cache_miss_never_fetches_and_is_reported(monkeypatch, tmp_path):
    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline mode must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", unexpected_network)
    pricing = RegionalCatalogPricing(cache_dir=tmp_path, offline=True)
    assert pricing.on_demand_hourly_quote("m7i.large") is None
    assert pricing.pricing_errors == {"RegionalCatalogUnavailable:AmazonEC2:eu-central-1"}
    assert pricing.on_demand_hourly_quote("m7i.large", "../etc") is None
    assert "RegionalCatalogInvalid:AmazonEC2:../etc" in pricing.pricing_errors


@pytest.mark.parametrize("payload", [_offer()[:-1], _offer(service="AmazonRDS"), b"not-json"])
def test_invalid_or_incomplete_offer_is_not_cached(monkeypatch, tmp_path, payload):
    calls = []

    @contextmanager
    def stream(*args, **kwargs):
        calls.append(1)
        yield _Response(payload)

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", stream)
    pricing = RegionalCatalogPricing(cache_dir=tmp_path)
    assert pricing.on_demand_hourly_quote("m7i.large") is None
    assert pricing.on_demand_hourly_quote("m7i.large") is None
    assert len(calls) == 1
    assert any("RegionalCatalogUnavailable" in error for error in pricing.pricing_errors)
    cache_dir = tmp_path / "optimizemycosts" / "regional-v1" / "AmazonEC2"
    assert not list(cache_dir.iterdir())


def test_stale_cache_warns_when_refresh_fails(monkeypatch, tmp_path):
    calls = []
    _mock_offers(monkeypatch, calls)
    pricing = RegionalCatalogPricing(cache_dir=tmp_path)
    assert pricing.on_demand_hourly_quote("m7i.large") is not None
    assert pricing.on_demand_hourly_quote("m7i.large", "eu-west-1") is not None
    cache_path = tmp_path / "optimizemycosts" / "regional-v1" / "AmazonEC2" / "eu-central-1.json.gz"
    other_cache_path = cache_path.with_name("eu-west-1.json.gz")
    old = cache_path.stat().st_mtime - timedelta(days=2).total_seconds()
    os.utime(cache_path, (old, old))
    os.utime(other_cache_path, (old, old))

    failed_calls = []
    @contextmanager
    def failed(*args, **kwargs):
        failed_calls.append(1)
        raise httpx.ConnectError("network down")
        yield

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", failed)
    pricing = RegionalCatalogPricing(cache_dir=tmp_path)
    assert pricing.on_demand_hourly_quote("m7i.large").amount == 0.1
    assert pricing.on_demand_hourly_quote("m7i.large", "eu-west-1").amount == 0.1
    assert pricing.on_demand_hourly_quote("m7i.large").amount == 0.1
    assert len(failed_calls) == 2
    assert pricing.pricing_errors == {
        "RegionalCatalogRefreshFailed:AmazonEC2:eu-central-1:ConnectError",
        "RegionalCatalogRefreshFailed:AmazonEC2:eu-west-1:ConnectError",
    }


def test_oversized_download_is_rejected_without_leaving_cache(monkeypatch, tmp_path):
    calls = []
    _mock_offers(monkeypatch, calls)
    monkeypatch.setattr("optimizemycosts.pricing.regional._MAX_OFFER_BYTES", 10)
    pricing = RegionalCatalogPricing(cache_dir=tmp_path)
    assert pricing.on_demand_hourly_quote("m7i.large") is None
    assert "RegionalCatalogUnavailable:AmazonEC2:eu-central-1:ValueError" in pricing.pricing_errors
    assert not list((tmp_path / "optimizemycosts" / "regional-v1" / "AmazonEC2").iterdir())


def test_fargate_loads_ecs_offer_and_combines_cpu_and_memory(monkeypatch, tmp_path):
    offer = json.loads(_offer(service="AmazonECS"))
    products = {}
    terms = {}
    for sku, usage, price in (
        ("cpu", "EUC1-Fargate-vCPU-Hours:perCPU", "0.04656"),
        ("memory", "EUC1-Fargate-GB-Hours", "0.00511"),
    ):
        products[sku] = {
            "sku": sku,
            "productFamily": "Compute",
            "attributes": {
                "servicecode": "AmazonECS",
                "regionCode": "eu-central-1",
                "usagetype": usage,
            },
        }
        terms[sku] = {
            f"{sku}.term": {
                "priceDimensions": {
                    f"{sku}.dimension": {
                        "unit": "hours", "beginRange": "0", "pricePerUnit": {"USD": price}
                    }
                }
            }
        }
    offer["products"] = products
    offer["terms"]["OnDemand"] = terms
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        yield _Response(json.dumps(offer).encode())

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", stream)
    pricing = RegionalCatalogPricing(cache_dir=tmp_path)
    assert pricing.fargate_hourly_quote(0, 1024) is None
    assert not calls
    quote = pricing.fargate_hourly_quote(512, 1024)
    assert quote is not None
    assert quote.amount == pytest.approx(0.04656 * 0.5 + 0.00511)
    assert quote.sku == "cpu,memory"
    assert len(calls) == 1 and "/AmazonECS/" in calls[0]


def test_estimate_fetches_only_required_service_and_offline_reports_missing(monkeypatch, tmp_path):
    calls = []
    _mock_offers(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tf").write_text(
        'resource "aws_instance" "example" { instance_type = "m7i.large" }\n'
        'resource "aws_s3_bucket" "unsupported" { bucket = "example" }\n'
    )
    result = CliRunner().invoke(app, [
        "estimate", str(source), "--pricing-source", "aws-regional", "--json"
    ])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["resources"][0]["monthly_usd"] == 73.0
    assert payload["resources"][0]["catalog_pricing"]["sku"] == "linux-sku"
    assert payload["resources"][1]["status"] == "unknown"
    assert len(calls) == 1 and "/AmazonEC2/" in calls[0][1]

    result = CliRunner().invoke(app, [
        "estimate", str(source), "--region", "us-west-2", "--offline",
        "--pricing-source", "aws-regional", "--json",
    ])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["resources"][0]["monthly_usd"] is None
    assert "RegionalCatalogUnavailable:AmazonEC2:us-west-2" in payload["pricing_note"]
    assert len(calls) == 1


def test_redshift_regional_offer_in_an_additional_region_and_offline_cache(monkeypatch, tmp_path):
    region = "eu-north-1"
    payload = json.loads(_offer(service="AmazonRedshift", region=region))
    payload["products"] = {
        "redshift-sku": {
            "sku": "redshift-sku",
            "productFamily": "Compute Instance",
            "attributes": {
                "servicecode": "AmazonRedshift",
                "regionCode": region,
                "locationType": "AWS Region",
                "instanceType": "ra3.xlplus",
                "operation": "RunComputeNode:0001",
                "usagetype": "EUN1-Node:ra3.xlplus",
            },
        }
    }
    payload["terms"]["OnDemand"] = {
        "redshift-sku": {
            "term": {"priceDimensions": {
                "dimension": {
                    "unit": "Hrs", "beginRange": "0", "endRange": "Inf",
                    "pricePerUnit": {"USD": "1.25"},
                }
            }}
        }
    }
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        yield _Response(json.dumps(payload).encode())

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", stream)
    pricing = RegionalCatalogPricing(region=region, cache_dir=tmp_path)
    quote = pricing.redshift_node_hourly_quote("ra3.xlplus")
    assert quote is not None
    assert (quote.sku, quote.amount) == ("redshift-sku", 1.25)
    assert calls == [
        "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonRedshift/current/eu-north-1/index.json"
    ]
    offline = RegionalCatalogPricing(region=region, cache_dir=tmp_path, offline=True)
    assert offline.redshift_node_hourly_quote("ra3.xlplus").amount == 1.25
    assert len(calls) == 1


def test_plan_scan_uses_lazy_catalog(monkeypatch, tmp_path):
    calls = []
    _mock_offers(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({
        "format_version": "1.2",
        "resource_changes": [{
            "address": "aws_instance.demo",
            "mode": "managed",
            "type": "aws_instance",
            "change": {
                "actions": ["create"],
                "before": None,
                "after": {"instance_type": "m7i.large"},
            },
        }],
    }))
    result = CliRunner().invoke(app, [
        "scan-plan", str(plan), "--pricing-source", "aws-regional", "--json"
    ])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["findings"][0]["optimized_monthly_cost"] == 73.0
    assert payload["findings"][0]["meta"]["catalog_pricing"]["after"]["sku"] == "linux-sku"
    assert len(calls) == 1 and "/AmazonEC2/" in calls[0][1]


def _create_export_fixture(tmp_path, service, *, price="0.1", version="20260102000000"):
    source = tmp_path / "producer"
    catalog = OfferCatalog(cache_dir=source)
    target = catalog.root / "offers" / service / "eu-central-1.sqlite3"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.loads(_offer(service=service, price=price))
    payload["version"] = version
    raw = tmp_path / f"{service}.json"
    raw.write_text(json.dumps(payload))
    OfferCatalog._build_database(raw, target, service, "eu-central-1")


@contextmanager
def _serve_catalog(directory, requests):
    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            super().do_GET()

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(directory)))
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_distributed_export_estimate_and_offline_cache(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonEC2")
    _create_export_fixture(tmp_path, "AmazonRDS")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    directory = tmp_path / "distribution"
    runner = CliRunner()
    exported = runner.invoke(app, ["catalog", "export", str(directory)])
    assert exported.exit_code == 0, exported.output
    assert json.loads(exported.stdout)["offers"] == 2
    manifest = json.loads((directory / "manifest.json").read_text())
    ec2_hash = manifest["offers"]["AmazonEC2"]["eu-central-1"]["sha256"]
    rds_hash = manifest["offers"]["AmazonRDS"]["eu-central-1"]["sha256"]
    source = tmp_path / "terraform"
    source.mkdir()
    (source / "main.tf").write_text(
        'resource "aws_instance" "example" { instance_type = "m7i.large" }\n'
        'resource "aws_s3_bucket" "unsupported" { bucket = "private-example" }\n'
    )
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    requests = []
    with _serve_catalog(directory, requests) as url:
        original_stream = httpx.stream

        def local_only(method, target, **kwargs):
            assert target.startswith(url + "/")
            return original_stream(method, target, **kwargs)

        monkeypatch.setattr("optimizemycosts.pricing.catalog_distribution.httpx.stream", local_only)
        args = ["estimate", str(source), "--pricing-source", "distributed", "--catalog-url", url, "--json"]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["resources"][0]["monthly_usd"] == 73.0
        assert payload["resources"][1]["monthly_usd"] is None
        assert requests == ["/manifest.json", f"/objects/{ec2_hash}.sqlite3"]
        assert all(rds_hash not in request and "private-example" not in request for request in requests)

        plan = tmp_path / "plan.json"
        plan.write_text(json.dumps({
            "format_version": "1.2",
            "resource_changes": [{
                "address": "aws_instance.demo", "mode": "managed", "type": "aws_instance",
                "change": {"actions": ["create"], "before": None, "after": {"instance_type": "m7i.large"}},
            }],
        }))
        result = runner.invoke(app, [
            "scan-plan", str(plan), "--pricing-source", "distributed", "--catalog-url", url, "--offline", "--json",
        ])
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["findings"][0]["optimized_monthly_cost"] == 73.0
        result = runner.invoke(app, [
            "catalog", "prices", "AmazonEC2", "--region", "eu-central-1",
            "--catalog-url", url, "--sku", "linux-sku", "--offline",
        ])
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["products"][0]["product"]["attributes"]["instanceType"] == "m7i.large"
        assert len(requests) == 2

    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline mode must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.catalog_distribution.httpx.stream", unexpected_network)
    result = runner.invoke(app, args + ["--offline"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["resources"][0]["monthly_usd"] == 73.0


def test_distributed_rejects_tampered_shard_without_aws_fallback(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonEC2")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    directory = tmp_path / "distribution"
    runner = CliRunner()
    assert runner.invoke(app, ["catalog", "export", str(directory)]).exit_code == 0
    manifest = json.loads((directory / "manifest.json").read_text())
    digest = manifest["offers"]["AmazonEC2"]["eu-central-1"]["sha256"]
    (directory / "objects" / f"{digest}.sqlite3").write_bytes(b"tampered")
    source = tmp_path / "terraform"
    source.mkdir()
    (source / "main.tf").write_text('resource "aws_instance" "x" { instance_type = "m7i.large" }')
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    requests = []
    with _serve_catalog(directory, requests) as url:
        original_stream = httpx.stream

        def local_only(method, target, **kwargs):
            assert target.startswith(url + "/")
            return original_stream(method, target, **kwargs)

        monkeypatch.setattr("optimizemycosts.pricing.catalog_distribution.httpx.stream", local_only)
        result = runner.invoke(app, [
            "estimate", str(source), "--pricing-source", "distributed", "--catalog-url", url, "--json",
        ])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["resources"][0]["monthly_usd"] is None
    assert "SHA-256 mismatch" in payload["pricing_note"]
    assert requests == ["/manifest.json", f"/objects/{digest}.sqlite3"]


@pytest.mark.parametrize("url", ["http://example.com", "http://localhost:bad", "https://user:pass@example.com"])
def test_distributed_rejects_invalid_catalog_urls(tmp_path, url):
    result = CliRunner().invoke(app, [
        "estimate", str(tmp_path), "--pricing-source", "distributed", "--catalog-url", url, "--json",
    ])
    assert result.exit_code == 2
    assert "catalog url" in result.output.lower()


def test_export_preserves_published_manifest_when_source_is_invalid(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonEC2")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    directory = tmp_path / "distribution"
    runner = CliRunner()
    assert runner.invoke(app, ["catalog", "export", str(directory)]).exit_code == 0
    previous = (directory / "manifest.json").read_bytes()
    source = OfferCatalog(cache_dir=tmp_path / "producer").root / "offers" / "AmazonEC2" / "eu-central-1.sqlite3"
    source.write_bytes(b"broken")
    result = runner.invoke(app, ["catalog", "export", str(directory)])
    assert result.exit_code == 2
    assert (directory / "manifest.json").read_bytes() == previous


def test_distributed_refreshes_changed_shard_without_replacing_old_export(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonEC2")
    producer = tmp_path / "producer"
    monkeypatch.setenv("XDG_CACHE_HOME", str(producer))
    directory = tmp_path / "distribution"
    runner = CliRunner()
    assert runner.invoke(app, ["catalog", "export", str(directory)]).exit_code == 0
    old_manifest = json.loads((directory / "manifest.json").read_text())
    old_hash = old_manifest["offers"]["AmazonEC2"]["eu-central-1"]["sha256"]
    source = tmp_path / "terraform"
    source.mkdir()
    (source / "main.tf").write_text('resource "aws_instance" "x" { instance_type = "m7i.large" }')
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    requests = []
    with _serve_catalog(directory, requests) as url:
        args = ["estimate", str(source), "--pricing-source", "distributed", "--catalog-url", url, "--json"]
        first = runner.invoke(app, args)
        assert json.loads(first.stdout)["resources"][0]["monthly_usd"] == 73.0
        path = OfferCatalog(cache_dir=producer).root / "offers" / "AmazonEC2" / "eu-central-1.sqlite3"
        path.unlink()
        _create_export_fixture(tmp_path, "AmazonEC2", price="0.2", version="20260203000000")
        monkeypatch.setenv("XDG_CACHE_HOME", str(producer))
        assert runner.invoke(app, ["catalog", "export", str(directory)]).exit_code == 0
        new_manifest = json.loads((directory / "manifest.json").read_text())
        new_hash = new_manifest["offers"]["AmazonEC2"]["eu-central-1"]["sha256"]
        assert old_hash != new_hash
        assert (directory / "objects" / f"{old_hash}.sqlite3").is_file()
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
        manifest_path = next((tmp_path / "consumer").rglob("manifest.json"))
        old = manifest_path.stat().st_mtime - timedelta(days=2).total_seconds()
        os.utime(manifest_path, (old, old))
        second = runner.invoke(app, args)
        assert second.exit_code == 0, second.output
        assert json.loads(second.stdout)["resources"][0]["monthly_usd"] == 146.0
        assert requests == [
            "/manifest.json", f"/objects/{old_hash}.sqlite3",
            "/manifest.json", f"/objects/{new_hash}.sqlite3",
        ]

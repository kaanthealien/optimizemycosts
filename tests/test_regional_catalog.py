import errno
import hashlib
import json
import os
import threading
from decimal import Decimal
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.catalog_oci import _export_oci_catalog
from optimizemycosts.pricing.catalog_prepare import prepare_oci_catalog
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError
from optimizemycosts.pricing.model_audit import audit_usage_models
from optimizemycosts.pricing.catalog_registry import RegistryCatalog
from optimizemycosts.pricing.distributed import (
    DEFAULT_DISTRIBUTED_CATALOG_URL,
    DistributedCatalogPricing,
    HybridCatalogPricing,
)
from optimizemycosts.pricing.regional import RegionalCatalogPricing
from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.pricing.usage import estimate_usage, load_usage, s3_standard_storage
from optimizemycosts.pricing.usage_profiles import profile_usage
from optimizemycosts.scanner.static_cost import estimate_root_module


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
                "locationType": "AWS Region",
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
                "locationType": "AWS Region",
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


def test_static_estimate_resolves_resource_and_provider_regions_across_files(monkeypatch, tmp_path):
    calls = []
    prices = {"eu-west-1": "0.1", "us-west-2": "0.2", "us-east-1": "0.3"}

    @contextmanager
    def stream(method, url, **kwargs):
        region = url.split("/")[-2]
        calls.append(region)
        yield _Response(_offer(region=region, price=prices[region]))

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", stream)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    source = tmp_path / "source"
    source.mkdir()
    (source / "providers.tf").write_text("""
        provider "aws" { region = "eu-west-1" }
        provider "aws" { alias = "west" region = "us-west-2" }
        provider "aws" { alias = "unknown" region = var.region }
    """)
    (source / "main.tf").write_text("""
        resource "aws_instance" "default" { instance_type = "m7i.large" }
        resource "aws_instance" "west" { instance_type = "m7i.large" provider = aws.west }
        resource "aws_instance" "override" { instance_type = "m7i.large" provider = aws.west region = "us-east-1" }
        resource "aws_instance" "dynamic" { instance_type = "m7i.large" region = var.region }
        resource "aws_instance" "unknown" { instance_type = "m7i.large" provider = aws.unknown }
        resource "aws_instance" "missing" { instance_type = "m7i.large" provider = aws.missing region = "us-east-1" }
    """)
    result = CliRunner().invoke(app, ["estimate", str(source), "--pricing-source", "aws-regional", "--json"])
    assert result.exit_code == 0, result.output
    rows = {row["address"]: row for row in json.loads(result.stdout)["resources"]}
    for name, region, source_name, amount in (
        ("default", "eu-west-1", "provider", 73.0),
        ("west", "us-west-2", "provider", 146.0),
        ("override", "us-east-1", "resource", 219.0),
    ):
        row = rows[f"aws_instance.{name}"]
        assert (row["region"], row["region_source"], row["monthly_usd"]) == (region, source_name, amount)
    for name in ("dynamic", "unknown", "missing"):
        row = rows[f"aws_instance.{name}"]
        assert row["region"] is None and row["status"] == "unknown" and row["monthly_usd"] is None
    assert set(calls) == set(prices)
    offline = CliRunner().invoke(app, ["estimate", str(source), "--pricing-source", "aws-regional", "--offline", "--json"])
    assert offline.exit_code == 0, offline.output
    assert len(calls) == 3


def test_usage_scenarios_use_resolved_regions_and_reject_dynamic_region(tmp_path):
    _create_usage_fixtures(tmp_path)
    payload = json.loads((tmp_path / "AmazonSNS-usage.json").read_text())
    requested_regions = []

    class FixtureCatalog:
        def prices(self, service, region, **kwargs):
            assert service == "AmazonSNS"
            assert kwargs["attributes"]["regionCode"] == region
            requested_regions.append(region)
            product = payload["products"]["sns-standard"].copy()
            product["attributes"] = {**product["attributes"], "regionCode": region}
            term = payload["terms"]["OnDemand"]["sns-standard"]
            return {"products": [{"product": product, "terms": {"OnDemand": term}}],
                    "next_offset": None, "publication_date": payload["publicationDate"], "warnings": []}

    (tmp_path / "providers.tf").write_text('provider "aws" { alias = "west" region = "us-west-2" }')
    (tmp_path / "main.tf").write_text("""
        resource "aws_sns_topic" "west" { fifo_topic = false provider = aws.west }
        resource "aws_sns_topic" "override" { fifo_topic = false provider = aws.west region = "eu-west-1" }
        resource "aws_sns_topic" "dynamic" { fifo_topic = false region = var.region }
    """)
    pricing = RegionalCatalogPricing(region="eu-central-1", cache_dir=tmp_path, offline=True)
    usage = {"aws_sns_topic.west": {"monthly_standard_request_units": Decimal(150)},
             "aws_sns_topic.override": {"monthly_standard_request_units": Decimal(150)}}
    result = estimate_root_module(tmp_path, pricing, usage=usage, usage_catalog=FixtureCatalog())
    rows = {row["address"]: row for row in result["resources"]}
    assert (rows["aws_sns_topic.west"]["region"], rows["aws_sns_topic.west"]["monthly_usd"]) == ("us-west-2", 1.0)
    assert (rows["aws_sns_topic.override"]["region"], rows["aws_sns_topic.override"]["monthly_usd"]) == ("eu-west-1", 1.0)
    assert requested_regions == ["us-west-2", "eu-west-1"]
    with pytest.raises(ValueError, match="region cannot be resolved"):
        estimate_root_module(tmp_path, pricing, usage={"aws_sns_topic.dynamic": {"monthly_standard_request_units": Decimal(1)}},
                             usage_catalog=FixtureCatalog())


@pytest.mark.parametrize("providers", [
    'provider "aws" { region = var.region }',
    'provider "aws" { region = "eu-west-1" } provider "aws" { region = "us-east-1" }',
])
def test_unresolved_or_duplicate_default_provider_never_uses_assumed_region(tmp_path, providers):
    (tmp_path / "main.tf").write_text(
        providers + '\nresource "aws_instance" "data" { instance_type = "m7i.large" }'
    )
    pricing = RegionalCatalogPricing(region="eu-central-1", cache_dir=tmp_path, offline=True)
    row = estimate_root_module(tmp_path, pricing)["resources"][0]
    assert row["region"] is None
    assert row["monthly_usd"] is None
    assert "provider" in row["reason"].lower()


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


def test_opensearch_regional_and_distributed_catalog_prices_work_offline(monkeypatch, tmp_path):
    region = "eu-north-1"
    payload = json.loads(_offer(service="AmazonES", region=region))
    payload["version"] = "20261125000000"
    payload["products"] = {"node": {
        "sku": "node", "productFamily": "Amazon OpenSearch Service Instance",
        "attributes": {
            "servicecode": "AmazonES", "regionCode": region, "locationType": "AWS Region",
            "instanceType": "m6g.large.search", "operation": "ESDomain",
            "usagetype": "EUN1-ESInstance:m6g.large",
        },
    }}
    payload["terms"]["OnDemand"] = {"node": {"term": {"priceDimensions": {"dimension": {
        "unit": "Hrs", "beginRange": "0", "endRange": "Inf", "pricePerUnit": {"USD": "0.12"},
    }}}}}

    @contextmanager
    def stream(method, url, **kwargs):
        yield _Response(json.dumps(payload).encode())

    with monkeypatch.context() as regional_patch:
        regional_patch.setattr("optimizemycosts.pricing.regional.httpx.stream", stream)
        regional = RegionalCatalogPricing(region=region, cache_dir=tmp_path / "regional")
        assert regional.opensearch_node_hourly_quote("m6g.large.search").amount == 0.12
        offline = RegionalCatalogPricing(region=region, cache_dir=tmp_path / "regional", offline=True)
        assert offline.opensearch_node_hourly_quote("m6g.large.search").amount == 0.12

    producer = tmp_path / "producer"
    catalog = OfferCatalog(cache_dir=producer)
    database = catalog.root / "offers" / "AmazonES" / f"{region}.sqlite3"
    database.parent.mkdir(parents=True)
    raw = tmp_path / "offer.json"
    raw.write_text(json.dumps(payload))
    OfferCatalog._build_database(raw, database, "AmazonES", region)
    monkeypatch.setenv("XDG_CACHE_HOME", str(producer))
    export = tmp_path / "export"
    result = CliRunner().invoke(app, ["catalog", "export", str(export)])
    assert result.exit_code == 0, result.output
    requests = []
    with _serve_catalog(export, requests) as url:
        distributed = DistributedCatalogPricing(url, region=region, cache_dir=tmp_path / "consumer")
        quote = distributed.opensearch_node_hourly_quote("m6g.large.search")
        assert quote is not None and quote.amount == 0.12
    offline = DistributedCatalogPricing(url, region=region, cache_dir=tmp_path / "consumer", offline=True)
    assert offline.opensearch_node_hourly_quote("m6g.large.search").amount == 0.12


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


def _create_s3_fixture(tmp_path):
    catalog = OfferCatalog(cache_dir=tmp_path / "producer")
    target = catalog.root / "offers" / "AmazonS3" / "eu-central-1.sqlite3"
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = tmp_path / "s3.json"
    raw.write_text(json.dumps({
        "offerCode": "AmazonS3", "version": "20260102000000",
        "publicationDate": "2026-01-02T00:00:00Z",
        "products": {"S3SKU": {
            "sku": "S3SKU", "productFamily": "Storage",
            "attributes": {
                "regionCode": "eu-central-1", "storageClass": "General Purpose",
                "volumeType": "Standard", "operation": "", "usagetype": "EUC1-TimedStorage-ByteHrs",
            },
        }},
        "terms": {"OnDemand": {"S3SKU": {"term": {
            "effectiveDate": "2026-01-01T00:00:00Z", "termAttributes": {},
            "priceDimensions": {
                "first": {"unit": "GB-Mo", "beginRange": "0", "endRange": "100",
                          "pricePerUnit": {"USD": "0.02"}, "appliesTo": []},
                "second": {"unit": "GB-Mo", "beginRange": "100", "endRange": "Inf",
                           "pricePerUnit": {"USD": "0.01"}, "appliesTo": []},
            },
        }}}},
    }))
    OfferCatalog._build_database(raw, target, "AmazonS3", "eu-central-1")


def _create_usage_fixtures(tmp_path):
    services = {
        "AWSLambda": [
            ("lambda-request-x86", "Serverless", {"group": "AWS-Lambda-Requests"},
             "Request", "Request", [("0", "Inf", "0.0000002")]),
            ("lambda-duration-x86", "Serverless", {"group": "AWS-Lambda-Duration"},
             "Lambda-GB-Second", "Lambda-GB-Second", [("0", "Inf", "0.000016")]),
            ("lambda-request-arm", "Serverless", {"group": "AWS-Lambda-Requests-ARM"},
             "Request-ARM", "Requests", [("0", "Inf", "0.0000002")]),
            ("lambda-duration-arm", "Serverless", {"group": "AWS-Lambda-Duration-ARM"},
             "Lambda-GB-Second-ARM", "Lambda-GB-Second", [("0", "Inf", "0.00001")]),
        ],
        "AmazonCloudWatch": [
            ("logs-ingest", "Data Payload", {"group": "Ingested Logs",
             "groupDescription": "Existing system, application, and custom log files",
             "operation": "PutLogEvents", "version": "Current"},
             "DataProcessing-Bytes", "GB", [("0", "Inf", "0.6")]),
            ("logs-storage", "Storage Snapshot", {"group": "Amazon CloudWatch Standard Storage pricing current",
             "version": "Current"}, "TimedStorage-ByteHrs", "GB-Mo", [("0", "Inf", "0.03")]),
        ],
        "AmazonECR": [
            ("ecr-storage", "EC2 Container Registry", {"storageType": "S3"},
             "TimedStorage-ByteHrs", "GB-Mo", [("0", "Inf", "0.1")]),
        ],
        "AmazonApiGateway": [
            ("http-api", "API Calls", {"description": "HTTP API Requests", "operation": "ApiGatewayHttpApi"},
             "ApiGatewayHttpRequest", "Requests", [("0", "100", "0.02"), ("100", "Inf", "0.01")]),
        ],
        "AWSQueueService": [
            ("sqs-standard", "API Request", {"group": "SQS-APIRequest-Tier1", "queueType": "Standard"},
             "Requests-Tier1", "Requests", [("0", "100", "0.02"), ("100", "Inf", "0.01")]),
            ("sqs-fifo", "API Request", {"group": "SQS-APIRequest-Tier1", "queueType": "FIFO (first-in, first-out)"},
             "Requests-FIFO-Tier1", "Requests", [("0", "Inf", "0.03")]),
        ],
        "AmazonDynamoDB": [
            ("ddb-read", "Amazon DynamoDB PayPerRequest Throughput",
             {"group": "DDB-ReadUnits", "operation": "PayPerRequestThroughput"},
             "ReadRequestUnits", "ReadRequestUnits", [("0", "Inf", "0.001")]),
            ("ddb-write", "Amazon DynamoDB PayPerRequest Throughput",
             {"group": "DDB-WriteUnits", "operation": "PayPerRequestThroughput"},
             "WriteRequestUnits", "WriteRequestUnits", [("0", "Inf", "0.002")]),
            ("ddb-storage", "Database Storage", {"volumeType": "Amazon DynamoDB - Indexed DataStore"},
             "TimedStorage-ByteHrs", "GB-Mo", [("0", "25", "0"), ("25", "Inf", "0.25")]),
        ],
        "AmazonSNS": [
            ("sns-fifo", None, {"group": "SNS-FIFO-Requests"},
             "F-Request-Tier1", "Requests", [("0", "Inf", "0.04")]),
            ("sns-standard", "API Request", {"group": "SNS-Requests-Tier1"},
             "Requests-Tier1", "Requests", [("0", "100", "0"), ("100", "Inf", "0.02")]),
        ],
        "AmazonAthena": [
            ("athena-sql", "Athena Queries",
             {"description": "Charged for total data scanned per query with a minimum 10MB for each successful or cancelled queries"},
             "DataScannedInTB", "Terabytes", [("0", "Inf", "5")]),
            ("athena-spark", "Athena Spark",
             {"operation": "Spark_Execution", "nodeType": "NA", "nodeSize": "1"},
             "CodeExecutionInDPUHours", "DPU-Hour", [("0", "Inf", "0.35")]),
        ],
        "AmazonKinesis": [
            ("kinesis-shard", "Kinesis Streams", {"group": "Provisioned shard hour", "operation": "shardHourStorage"},
             "Storage-ShardHour", "ShardHour", [("0", "Inf", "0.015")]),
            ("kinesis-put", "Kinesis Streams", {"group": "Payload Units", "operation": "PutRequest"},
             "PutRequestPayloadUnits", "PutRequest", [("0", "Inf", "0.000000014")]),
        ],
        "AWSSecretsManager": [
            ("secret", "Secret", {"group": "AWSSecretsManager-Secret"},
             "AWSSecretsManager-Secrets", "Secrets", [("0", "Inf", "0.4")]),
            ("secret-api", "API Request", {"group": "AWSSecretsManager-APIRequest"},
             "AWSSecretsManagerAPIRequest", "API Requests", [("0", "Inf", "0.000005")]),
        ],
        "awskms": [
            ("kms-key", "Encryption Key", {},
             "KMS-Keys", "Keys", [("0", "Inf", "1")]),
            ("kms-api", "API Request", {"group": "awskms-APIRequest-All"},
             "KMS-Requests", "Requests", [("0", "Inf", "0.000003")]),
        ],
    }
    catalog = OfferCatalog(cache_dir=tmp_path / "producer")
    for service, products in services.items():
        payload = {"offerCode": service, "version": "20260102000000",
                   "publicationDate": "2026-01-02T00:00:00Z", "products": {}, "terms": {"OnDemand": {}}}
        for sku, family, attributes, suffix, unit, tiers in products:
            payload["products"][sku] = {"sku": sku, "productFamily": family, "attributes": {
                "regionCode": "eu-central-1", "operation": "",
                "usagetype": f'{"eu-central-1" if service == "awskms" else "EUC1"}-{suffix}', **attributes,
            }}
            payload["terms"]["OnDemand"][sku] = {"term": {
                "effectiveDate": "2026-01-01T00:00:00Z", "termAttributes": {},
                "priceDimensions": {str(i): {"unit": unit, "beginRange": begin, "endRange": end,
                    "pricePerUnit": {"USD": rate}, "appliesTo": []}
                    for i, (begin, end, rate) in enumerate(tiers)},
            }}
        target = catalog.root / "offers" / service / "eu-central-1.sqlite3"
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = tmp_path / f"{service}-usage.json"
        raw.write_text(json.dumps(payload))
        OfferCatalog._build_database(raw, target, service, "eu-central-1")


def test_model_audit_checks_both_lambda_architectures(tmp_path):
    _create_usage_fixtures(tmp_path)
    payload = json.loads((tmp_path / "AWSLambda-usage.json").read_text())

    class FixtureCatalog(OfferCatalog):
        def prices(self, service, region, **kwargs):
            assert service == "AWSLambda"
            group = kwargs["attributes"]["group"]
            matching = [product for product in payload["products"].values()
                        if product["attributes"]["group"] == group]
            assert len(matching) == 1
            product = matching[0]
            return {"products": [{"product": product, "terms": {
                "OnDemand": payload["terms"]["OnDemand"][product["sku"]]
            }}], "next_offset": None, "publication_date": payload["publicationDate"], "warnings": []}

    catalog = FixtureCatalog(cache_dir=tmp_path, offline=True)
    report = audit_usage_models(catalog, ["aws_lambda_function"], ["eu-central-1"])
    assert report["counts"] == {"compatible": 4, "incompatible": 0, "unavailable": 0}
    assert {(row["architecture"], row["sku"]) for row in report["results"]} == {
        ("x86_64", "lambda-request-x86"), ("x86_64", "lambda-duration-x86"),
        ("arm64", "lambda-request-arm"), ("arm64", "lambda-duration-arm"),
    }


def test_usage_profiles_preserve_baseline_and_explicit_overrides(tmp_path):
    _create_s3_fixture(tmp_path)
    _create_usage_fixtures(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tf").write_text("""
        provider "aws" { region = "eu-central-1" }
        resource "aws_s3_bucket" "profile" {}
        resource "aws_s3_bucket" "override" {}
        resource "aws_s3_bucket" "dynamic" { count = var.unknown }
        resource "aws_lambda_function" "worker" { architectures = ["x86_64"] memory_size = 512 }
        resource "aws_lambda_function" "unknown" { architectures = var.architecture }
        resource "aws_sqs_queue" "fifo" { fifo_queue = true }
        resource "aws_sqs_queue" "default_standard" {}
        resource "aws_sqs_queue" "dynamic_fifo" { fifo_queue = var.fifo }
        resource "aws_kms_key" "key" {}
        resource "aws_secretsmanager_secret" "secret" {}
    """)
    usage_file = tmp_path / "usage.json"
    usage_file.write_text(json.dumps({"aws_s3_bucket.override": {"standard_storage_gb_month": 150}}))
    pricing = PublicCatalogPricing(region="eu-central-1", offline=True)
    class FixtureCatalog(OfferCatalog):
        def fetch(self, service, region, **kwargs):
            return self.root / "offers" / service / f"{region}.sqlite3", {"publicationDate": "2026-01-02T00:00:00Z"}

    catalog = FixtureCatalog(cache_dir=tmp_path / "producer", offline=True)
    baseline = estimate_root_module(source, pricing)
    result = estimate_root_module(
        source, pricing, usage=load_usage(usage_file), usage_catalog=catalog, usage_profile="small",
    )
    rows = {row["address"]: row for row in result["resources"]}
    baseline_rows = {row["address"]: row for row in baseline["resources"]}
    assert rows["aws_s3_bucket.profile"]["status"] == baseline_rows["aws_s3_bucket.profile"]["status"] == "unknown"
    assert rows["aws_s3_bucket.profile"]["usage_profile"]["monthly_usd"] == 2.0
    assert rows["aws_s3_bucket.override"]["status"] == "scenario"
    assert rows["aws_s3_bucket.override"]["monthly_usd"] == 2.5
    assert "usage_profile" not in rows["aws_s3_bucket.override"]
    assert rows["aws_lambda_function.worker"]["usage_profile"]["quantities"]["monthly_duration_gb_seconds"] == "100000"
    assert rows["aws_sqs_queue.fifo"]["usage_profile"]["quantities"] == {"monthly_fifo_request_units": "1000000"}
    assert rows["aws_sqs_queue.default_standard"]["status"] == "unknown"
    assert rows["aws_sqs_queue.default_standard"]["monthly_usd"] is None
    assert rows["aws_sqs_queue.default_standard"]["usage_profile"]["status"] == "scenario"
    assert rows["aws_sqs_queue.default_standard"]["usage_profile"]["quantities"] == {
        "monthly_standard_request_units": "1000000",
    }
    for address in ("aws_kms_key.key", "aws_secretsmanager_secret.secret"):
        assert rows[address]["status"] == baseline_rows[address]["status"] == "partial"
        assert rows[address]["monthly_usd"] == baseline_rows[address]["monthly_usd"]
        assert rows[address]["usage_profile"]["status"] == "scenario"
    for address in ("aws_s3_bucket.dynamic", "aws_lambda_function.unknown", "aws_sqs_queue.dynamic_fifo"):
        assert rows[address]["usage_profile"]["status"] == "unavailable"
        assert rows[address]["usage_profile"]["reason"]
    assert result["usage_profile"]["calculated"] == 6
    assert result["usage_profile"]["unavailable"] == 3
    assert result["cost_completeness"]["is_complete"] is False
    assert "usage_profile" not in baseline

    class MissingCatalog:
        def prices(self, service, region, **kwargs):
            raise OfferCatalogError("Offer is not cached.")

    missing = estimate_root_module(source, pricing, usage_catalog=MissingCatalog(), usage_profile="small")
    missing_rows = {row["address"]: row for row in missing["resources"]}
    assert missing_rows["aws_s3_bucket.profile"]["usage_profile"]["status"] == "unavailable"
    assert "Offer is not cached" in missing_rows["aws_s3_bucket.profile"]["usage_profile"]["reason"]


def test_static_null_and_default_null_vars_apply_provider_defaults_in_usage_paths(tmp_path):
    _create_usage_fixtures(tmp_path)
    source = tmp_path / "null_defaults"
    source.mkdir()
    (source / "main.tf").write_text("""
        provider "aws" { region = "eu-central-1" }
        variable "arch" { default = null }
        variable "unset_fifo" {}
        resource "aws_lambda_function" "null_defaults" {
          architectures = var.arch
          memory_size   = null
        }
        resource "aws_sqs_queue" "null_fifo" { fifo_queue = null }
        resource "aws_sqs_queue" "unset_fifo" { fifo_queue = var.unset_fifo }
    """)
    class FixtureCatalog(OfferCatalog):
        def fetch(self, service, region, **kwargs):
            return self.root / "offers" / service / f"{region}.sqlite3", {"publicationDate": "2026-01-02T00:00:00Z"}

    catalog = FixtureCatalog(cache_dir=tmp_path / "producer", offline=True)
    pricing = PublicCatalogPricing(region="eu-central-1", offline=True)
    profiled = estimate_root_module(source, pricing, usage_catalog=catalog, usage_profile="small")
    rows = {row["address"]: row for row in profiled["resources"]}
    assert rows["aws_lambda_function.null_defaults"]["usage_profile"]["status"] == "scenario"
    assert rows["aws_lambda_function.null_defaults"]["usage_profile"]["quantities"] == {
        "monthly_requests": "1000000", "monthly_duration_gb_seconds": "25000",
    }
    assert rows["aws_sqs_queue.null_fifo"]["usage_profile"]["status"] == "scenario"
    assert rows["aws_sqs_queue.null_fifo"]["usage_profile"]["quantities"] == {
        "monthly_standard_request_units": "1000000",
    }
    assert rows["aws_sqs_queue.unset_fifo"]["usage_profile"]["status"] == "unavailable"

    explicit = estimate_root_module(
        source, pricing, usage_catalog=catalog,
        usage={"aws_sqs_queue.null_fifo": {"monthly_standard_request_units": 1_000_000}},
    )
    explicit_rows = {row["address"]: row for row in explicit["resources"]}
    assert explicit_rows["aws_sqs_queue.null_fifo"]["status"] == "scenario"
    assert explicit_rows["aws_sqs_queue.null_fifo"]["monthly_usd"] is not None


def test_profile_values_cover_existing_models_and_scale_usage():
    from optimizemycosts.pricing.usage import _USAGE_FIELDS

    configurations = {
        "aws_sqs_queue": {"fifo_queue": True},
        "aws_sns_topic": {"fifo_topic": False},
        "aws_athena_workgroup": {"configuration": {"engine_version": {"selected_engine_version": "Athena engine version 3"}}},
        "aws_kinesis_stream": {"shard_count": 2},
        "aws_lb": {"load_balancer_type": "network"},
        "aws_flow_log": {"log_destination_type": "cloud-watch-logs"},
    }
    for resource_type, fields in _USAGE_FIELDS.items():
        attributes = configurations.get(resource_type, {})
        small = profile_usage("small", resource_type, attributes)
        large = profile_usage("large", resource_type, attributes)
        assert small and set(small) <= fields
        assert set(small) == set(large)
    assert profile_usage("large", "aws_s3_bucket", {})["standard_storage_gb_month"] == Decimal(10000)
    assert profile_usage("large", "aws_kinesis_stream", {"shard_count": 2})["monthly_standard_shard_hours"] == Decimal(1460)


def test_usage_profile_requires_a_regional_catalog(tmp_path):
    (tmp_path / "main.tf").write_text('resource "aws_s3_bucket" "data" {}')
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--usage-profile", "small"])
    assert result.exit_code == 2
    assert "--pricing-source aws-regional or distributed" in result.output


def test_aws_flow_log_usage_validation_and_profiles():
    from decimal import Decimal
    from optimizemycosts.pricing.usage_profiles import profile_usage
    from optimizemycosts.scanner.static_cost import _validate_usage_configuration

    assert profile_usage("small", "aws_flow_log", {"log_destination_type": "cloud-watch-logs"}) == {
        "monthly_cloudwatch_ingested_gb": Decimal(50),
    }
    assert profile_usage("medium", "aws_flow_log", {"log_destination_type": "s3"}) == {
        "monthly_s3_delivered_gb": Decimal(500),
    }
    with pytest.raises(ValueError, match="log_destination_type"):
        profile_usage("small", "aws_flow_log", {"log_destination_type": "kinesis-data-firehose"})

    # Omitted log_destination_type defaults to cloud-watch-logs.
    _validate_usage_configuration("aws_flow_log.cw", "aws_flow_log", {}, {"monthly_cloudwatch_ingested_gb": Decimal(10)})
    _validate_usage_configuration(
        "aws_flow_log.s3", "aws_flow_log", {"log_destination_type": "s3"}, {"monthly_s3_delivered_gb": Decimal(10)},
    )
    with pytest.raises(ValueError, match="S3 delivery"):
        _validate_usage_configuration("aws_flow_log.cw", "aws_flow_log", {}, {"monthly_s3_delivered_gb": Decimal(10)})
    with pytest.raises(ValueError, match="CloudWatch ingestion"):
        _validate_usage_configuration(
            "aws_flow_log.s3", "aws_flow_log", {"log_destination_type": "s3"}, {"monthly_cloudwatch_ingested_gb": Decimal(10)},
        )


def test_multiple_usage_scenarios_distributed_and_offline(monkeypatch, tmp_path):
    _create_s3_fixture(tmp_path)
    _create_usage_fixtures(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    runner = CliRunner()
    directory = tmp_path / "distribution"
    exported = runner.invoke(app, ["catalog", "export", str(directory)])
    assert exported.exit_code == 0, exported.output
    source = tmp_path / "terraform"
    source.mkdir()
    (source / "main.tf").write_text("""
        resource "aws_s3_bucket" "data" {}
        resource "aws_lambda_function" "x86" { architectures = ["x86_64"] }
        resource "aws_lambda_function" "arm" { architectures = ["arm64"] }
        resource "aws_lambda_function" "small" { architectures = ["x86_64"] }
        resource "aws_lambda_function" "unknown" { architectures = ["arm64"] }
        resource "aws_cloudwatch_log_group" "logs" { log_group_class = "STANDARD" }
        resource "aws_ecr_repository" "repo" {}
        resource "aws_apigatewayv2_api" "api" { protocol_type = "HTTP" }
        resource "aws_sqs_queue" "standard" { fifo_queue = false }
        resource "aws_sqs_queue" "fifo" { fifo_queue = true }
        resource "aws_dynamodb_table" "db" { billing_mode = "PAY_PER_REQUEST" table_class = "STANDARD" }
        resource "aws_sns_topic" "fifo" { fifo_topic = true }
        resource "aws_sns_topic" "standard" { fifo_topic = false }
        resource "aws_athena_workgroup" "sql" {
          configuration { engine_version { selected_engine_version = "Athena engine version 3" } }
        }
        resource "aws_athena_workgroup" "spark" {
          configuration { engine_version { selected_engine_version = "PySpark engine version 3" } }
        }
        resource "aws_kinesis_stream" "provisioned" {
          shard_count = 2
          stream_mode_details { stream_mode = "PROVISIONED" }
        }
        resource "aws_secretsmanager_secret" "secret" {}
        resource "aws_secretsmanager_secret" "unknown" {}
        resource "aws_kms_key" "key" {}
        resource "aws_kms_key" "unknown" {}
        resource "aws_other_resource" "manual" {}
        resource "aws_other_resource" "multiple" {}
    """)
    usage = tmp_path / "usage.json"
    usage.write_text(json.dumps({
        "aws_s3_bucket.data": {"standard_storage_gb_month": 150},
        "aws_lambda_function.x86": {"monthly_requests": 2000000, "monthly_duration_gb_seconds": 100000},
        "aws_lambda_function.arm": {"monthly_duration_gb_seconds": 100000},
        "aws_lambda_function.small": {"monthly_requests": 25000, "monthly_duration_gb_seconds": 312.5},
        "aws_cloudwatch_log_group.logs": {"standard_custom_ingested_gb": 10, "stored_gb_month": 20},
        "aws_ecr_repository.repo": {"active_storage_gb_month": 30},
        "aws_apigatewayv2_api.api": {"monthly_http_request_units": 150},
        "aws_sqs_queue.standard": {"monthly_standard_request_units": 150},
        "aws_sqs_queue.fifo": {"monthly_fifo_request_units": 100, "monthly_standard_request_units": 50},
        "aws_dynamodb_table.db": {"monthly_read_request_units": 1000, "monthly_write_request_units": 500,
                                  "stored_gb_month": 50},
        "aws_sns_topic.fifo": {"monthly_fifo_publish_requests": 100},
        "aws_sns_topic.standard": {"monthly_standard_request_units": 150},
        "aws_athena_workgroup.sql": {"monthly_on_demand_sql_billable_tb": 1.5},
        "aws_athena_workgroup.spark": {"monthly_spark_billable_dpu_hours": 10},
        "aws_kinesis_stream.provisioned": {"monthly_standard_shard_hours": 1460, "monthly_put_payload_units": 1000000},
        "aws_secretsmanager_secret.secret": {"secret_months": 1.5, "monthly_api_calls": 10000},
        "aws_kms_key.key": {"key_version_months": 1.5, "monthly_billable_standard_requests": 10000},
        "aws_other_resource.manual": {"catalog_scenario": {
            "offer_code": "AmazonS3", "sku": "S3SKU", "unit": "GB-Mo",
            "quantity": 150, "tier_start": 90, "period": "month",
        }},
        "aws_other_resource.multiple": {"catalog_scenarios": [
            {"offer_code": "AmazonS3", "sku": "S3SKU", "unit": "GB-Mo",
             "quantity": 20, "tier_start": 90, "period": "month"},
            {"offer_code": "AmazonS3", "sku": "S3SKU", "unit": "GB-Mo",
             "quantity": 10, "tier_start": 110, "period": "month"},
        ]},
    }))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    requests = []
    with _serve_catalog(directory, requests) as url:
        args = ["estimate", str(source), "--pricing-source", "distributed", "--catalog-url", url,
                "--usage-file", str(usage), "--json"]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        rows = {row["address"]: row for row in json.loads(result.stdout)["resources"]}
        for address, expected in {
            "aws_s3_bucket.data": 2.5, "aws_lambda_function.x86": 2.0,
            "aws_lambda_function.arm": 1.0, "aws_lambda_function.small": 0.01,
            "aws_cloudwatch_log_group.logs": 6.6,
            "aws_ecr_repository.repo": 3.0, "aws_apigatewayv2_api.api": 2.5,
            "aws_sqs_queue.standard": 2.5, "aws_sqs_queue.fifo": 4.0,
            "aws_dynamodb_table.db": 8.25, "aws_sns_topic.fifo": 4.0,
            "aws_sns_topic.standard": 1.0, "aws_athena_workgroup.sql": 7.5,
            "aws_athena_workgroup.spark": 3.5,
            "aws_kinesis_stream.provisioned": 21.91,
            "aws_secretsmanager_secret.secret": 0.65, "aws_kms_key.key": 1.53,
        }.items():
            assert rows[address]["status"] == "scenario"
            assert rows[address]["monthly_usd"] == expected
        assert rows["aws_lambda_function.unknown"]["monthly_usd"] is None
        assert "Usage quantities are unknown" in rows["aws_lambda_function.unknown"]["reason"]
        for address in ("aws_secretsmanager_secret.unknown", "aws_kms_key.unknown"):
            assert rows[address]["monthly_usd"] is None
            assert "Usage quantities are unknown" in rows[address]["reason"]
        manual = rows["aws_other_resource.manual"]
        assert manual["status"] == "manual-scenario" and manual["monthly_usd"] == 1.6
        assert "applicability" in manual["reason"]
        assert manual["catalog_pricing"]["sku"] == "S3SKU"
        multiple = rows["aws_other_resource.multiple"]
        assert multiple["status"] == "manual-scenario" and multiple["monthly_usd"] == 0.4
        assert [component["tier_start"] for component in multiple["catalog_pricing"]["components"]] == ["90", "110"]
        assert multiple["catalog_pricing"]["component_usd"] == "0.40"
        arm = rows["aws_lambda_function.arm"]["catalog_pricing"]["components"]
        assert set(arm) == {"monthly_duration_gb_seconds"}
        assert arm["monthly_duration_gb_seconds"]["sku"] == "lambda-duration-arm"
        assert rows["aws_apigatewayv2_api.api"]["catalog_pricing"]["components"]["monthly_http_request_units"]["tiers"][1]["quantity"] == "50"
        assert rows["aws_dynamodb_table.db"]["catalog_pricing"]["components"]["stored_gb_month"]["tiers"][0]["unit_price_usd"] == "0"
        assert len(requests) == 13
        before = list(requests)
        offline = runner.invoke(app, [*args, "--offline"])
        assert offline.exit_code == 0, offline.output
        assert requests == before
        profile_args = [
            "estimate", str(source), "--pricing-source", "distributed", "--catalog-url", url,
            "--usage-profile", "medium", "--offline",
        ]
        profile_result = runner.invoke(app, [*profile_args, "--json"])
        assert profile_result.exit_code == 0, profile_result.output
        profile_data = json.loads(profile_result.stdout)
        profiled = {row["address"]: row for row in profile_data["resources"]}
        assert profile_data["usage_profile"]["name"] == "medium"
        assert profiled["aws_s3_bucket.data"]["status"] == "unknown"
        assert profiled["aws_s3_bucket.data"]["usage_profile"]["quantities"] == {"standard_storage_gb_month": "1000"}
        assert profiled["aws_s3_bucket.data"]["usage_profile"]["status"] == "scenario"
        for address in (
            "aws_s3_bucket.data", "aws_lambda_function.arm", "aws_cloudwatch_log_group.logs",
            "aws_ecr_repository.repo", "aws_apigatewayv2_api.api", "aws_sqs_queue.fifo",
            "aws_dynamodb_table.db", "aws_sns_topic.fifo", "aws_athena_workgroup.sql",
            "aws_athena_workgroup.spark", "aws_kinesis_stream.provisioned",
        ):
            assert profiled[address]["usage_profile"]["status"] == "scenario", profiled[address]["usage_profile"]
        assert profile_data["cost_completeness"]["is_complete"] is False
        terminal = runner.invoke(app, profile_args)
        assert terminal.exit_code == 0, terminal.output
        assert "Illustrative" in terminal.output and "medium" in terminal.output
        assert "not measured usage" in terminal.output
        assert requests == before
        generic = runner.invoke(app, [
            "catalog", "estimate", "AmazonS3", "--region", "eu-central-1", "--sku", "S3SKU",
            "--unit", "GB-Mo", "--quantity", "20", "--tier-start", "90",
            "--catalog-url", url, "--offline",
        ])
        assert generic.exit_code == 0, generic.output
        assert json.loads(generic.stdout)["component_usd_rounded"] == 0.3
        assert requests == before


@pytest.mark.parametrize(("resource", "field", "value"), [
    ("aws_kms_key", "monthly_billable_standard_requests", 1.5),
    ("aws_kms_key", "monthly_billable_standard_requests", -1),
    ("aws_secretsmanager_secret", "monthly_api_calls", 1.5),
    ("aws_secretsmanager_secret", "monthly_api_calls", -1),
])
def test_secret_and_kms_usage_reject_invalid_request_counts(tmp_path, resource, field, value):
    path = tmp_path / "usage.json"
    path.write_text(json.dumps({f"{resource}.example": {field: value}}))
    with pytest.raises(ValueError):
        load_usage(path)


def test_kms_usage_rejects_mismatched_region_prefix(tmp_path):
    _create_usage_fixtures(tmp_path)
    offer = json.loads((tmp_path / "awskms-usage.json").read_text())

    class WrongRegionCatalog:
        def prices(self, service, region, **kwargs):
            product = offer["products"]["kms-key"]
            product["attributes"]["usagetype"] = "us-east-1-KMS-Keys"
            return {"products": [{"product": product, "terms": {
                "OnDemand": offer["terms"]["OnDemand"]["kms-key"],
            }}], "next_offset": None, "publication_date": offer["publicationDate"], "warnings": []}

    with pytest.raises(ValueError, match="Unexpected.*usage type"):
        estimate_usage(WrongRegionCatalog(), "eu-central-1", "aws_kms_key",
                       {"key_version_months": Decimal("1.5")})


@pytest.mark.parametrize(("field", "sku", "region", "usage_type"), [
    ("secret_months", "secret", "ap-southeast-1", "APS1-AWSSecretsManager-Secret"),
    ("monthly_api_calls", "secret-api", "eu-west-1", "EU-AWSSecretsManager-APIRequests"),
])
def test_secret_manager_regional_usage_type_variants(tmp_path, field, sku, region, usage_type):
    _create_usage_fixtures(tmp_path)
    offer = json.loads((tmp_path / "AWSSecretsManager-usage.json").read_text())

    class FixtureCatalog:
        def prices(self, service, region, **kwargs):
            product = offer["products"][sku]
            product["attributes"]["usagetype"] = usage_type
            product["attributes"]["regionCode"] = region
            return {"products": [{"product": product, "terms": {
                "OnDemand": offer["terms"]["OnDemand"][sku],
            }}], "next_offset": None, "publication_date": offer["publicationDate"], "warnings": []}

    amount, _, _ = estimate_usage(FixtureCatalog(), region, "aws_secretsmanager_secret",
                                   {field: Decimal(10000)})
    assert amount == (4000 if field == "secret_months" else 0.05)


@pytest.mark.parametrize(("field", "sku", "usage_type", "expected"), [
    ("monthly_standard_request_units", "sqs-standard", "Requests-RBP", 2.5),
    ("monthly_fifo_request_units", "sqs-fifo", "Requests-FIFO-RBP", 4.5),
])
def test_sqs_supports_us_east_regional_usage_types(tmp_path, field, sku, usage_type, expected):
    _create_usage_fixtures(tmp_path)
    raw = json.loads((tmp_path / "AWSQueueService-usage.json").read_text())
    product = raw["products"][sku]
    product["attributes"]["usagetype"] = usage_type
    product["attributes"]["regionCode"] = "us-east-1"
    data = {"products": [{"product": product, "terms": {"OnDemand": raw["terms"]["OnDemand"][sku]}}],
            "next_offset": None, "publication_date": raw["publicationDate"], "warnings": []}

    class FixtureCatalog:
        def prices(self, *args, **kwargs):
            return data

    amount, _, _ = estimate_usage(FixtureCatalog(), "us-east-1", "aws_sqs_queue", {field: Decimal(150)})
    assert amount == expected


@pytest.mark.parametrize(("resource", "entry", "message"), [
    ('resource "aws_lambda_function" "data" { architectures = var.arch }', {"monthly_requests": 1}, "architecture is required"),
    ('resource "aws_lambda_function" "data" { architectures = ["x86_64"] }',
     {"monthly_requests": 0.5}, "must be an integer"),
    ('resource "aws_cloudwatch_log_group" "data" { log_group_class = "INFREQUENT_ACCESS" }',
     {"stored_gb_month": 1}, "explicit STANDARD"),
    ('resource "aws_cloudwatch_log_group" "data" { log_group_class = var.cls }',
     {"stored_gb_month": 1}, "explicit STANDARD"),
    ('resource "aws_apigatewayv2_api" "data" { protocol_type = "WEBSOCKET" }',
     {"monthly_http_request_units": 1}, "explicit HTTP"),
    ('resource "aws_ecr_repository" "data" {}', {"active_storage_gb_month": -1}, "must be between"),
    ('resource "aws_ecr_repository" "data" {}', {}, "requires only"),
    ('resource "aws_sqs_queue" "data" { fifo_queue = var.fifo }', {"monthly_standard_request_units": 1}, "explicit boolean fifo_queue"),
    ('resource "aws_sqs_queue" "data" {}', {"monthly_fifo_request_units": 1}, "require a FIFO queue"),
    ('resource "aws_sqs_queue" "data" { fifo_queue = false }', {"monthly_fifo_request_units": 1}, "require a FIFO queue"),
    ('resource "aws_dynamodb_table" "data" {}',
     {"monthly_read_request_units": 1}, "PAY_PER_REQUEST"),
    ('resource "aws_dynamodb_table" "data" { billing_mode = "PROVISIONED" table_class = "STANDARD" }',
     {"monthly_read_request_units": 1}, "PAY_PER_REQUEST"),
    ('resource "aws_dynamodb_table" "data" { billing_mode = "PAY_PER_REQUEST" table_class = var.cls }',
     {"monthly_read_request_units": 1}, "STANDARD table class"),
    ('resource "aws_sns_topic" "data" { fifo_topic = false }',
     {"monthly_fifo_publish_requests": 1}, "FIFO publish requests require a FIFO topic"),
    ('resource "aws_sns_topic" "data" { fifo_topic = true }',
     {"monthly_standard_request_units": 1}, "Standard request units require a Standard topic"),
    ('resource "aws_sns_topic" "data" {}',
     {"monthly_fifo_publish_requests": 1}, "FIFO publish requests require a FIFO topic"),
    ('resource "aws_sns_topic" "data" { fifo_topic = var.fifo }',
     {"monthly_standard_request_units": 1}, "explicit boolean fifo_topic"),
    ('resource "aws_athena_workgroup" "data" {}',
     {"monthly_on_demand_sql_billable_tb": 1}, "explicit Athena engine version 3"),
    ('resource "aws_athena_workgroup" "data" { configuration { engine_version { selected_engine_version = "PySpark engine version 3" } } }',
     {"monthly_on_demand_sql_billable_tb": 1}, "explicit Athena engine version 3"),
    ('resource "aws_athena_workgroup" "data" { configuration { engine_version { selected_engine_version = var.engine } } }',
     {"monthly_on_demand_sql_billable_tb": 1}, "explicit Athena engine version 3"),
    ('resource "aws_athena_workgroup" "data" { configuration { engine_version { selected_engine_version = "Athena engine version 3" } } }',
     {"monthly_spark_billable_dpu_hours": 1}, "explicit PySpark engine version 3"),
    ('resource "aws_athena_workgroup" "data" { configuration { engine_version { selected_engine_version = "PySpark engine version 3" } } }',
     {"monthly_on_demand_sql_billable_tb": 1, "monthly_spark_billable_dpu_hours": 1}, "one usage field"),
    ('resource "aws_kinesis_stream" "data" { shard_count = 1 stream_mode_details { stream_mode = "ON_DEMAND" } }',
     {"monthly_standard_shard_hours": 1}, "explicit PROVISIONED"),
    ('resource "aws_kinesis_stream" "data" { shard_count = var.shards stream_mode_details { stream_mode = "PROVISIONED" } }',
     {"monthly_standard_shard_hours": 1}, "positive shard_count"),
    ('resource "aws_kinesis_stream" "data" { shard_count = 1 stream_mode_details { stream_mode = "PROVISIONED" } }',
     {"monthly_put_payload_units": 0.5}, "must be an integer"),
    ('resource "aws_other" "data" {}',
     {"catalog_scenario": {"offer_code": "AmazonS3", "sku": "S3SKU", "unit": "GB-Mo",
                           "quantity": 1, "tier_start": 0, "period": "day"}}, "period must be month"),
    ('resource "aws_other" "data" {}',
     {"catalog_scenario": {"offer_code": "AmazonS3", "sku": "S3SKU", "unit": "GB-Mo",
                           "quantity": 1, "tier_start": True, "period": "month"}}, "non-negative number"),
    ('resource "aws_other" "data" {}', {"catalog_scenarios": []}, "must be a non-empty list"),
    ('resource "aws_other" "data" {}', {"catalog_scenarios": [None]}, "component 1: catalog_scenario requires"),
])
def test_usage_rejects_ambiguous_or_invalid_scenarios(monkeypatch, tmp_path, resource, entry, message):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "main.tf").write_text(resource)
    resource_type = resource.split('"')[1]
    usage = tmp_path / "usage.json"
    usage.write_text(json.dumps({f"{resource_type}.data": entry}))
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--pricing-source", "aws-regional",
                                     "--offline", "--usage-file", str(usage), "--json"])
    assert result.exit_code == 2
    assert message in result.output


def test_usage_missing_offline_catalog_fails_explicitly(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "main.tf").write_text('resource "aws_ecr_repository" "data" {}')
    usage = tmp_path / "usage.json"
    usage.write_text('{"aws_ecr_repository.data":{"active_storage_gb_month":5}}')
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--pricing-source", "aws-regional",
                                     "--offline", "--usage-file", str(usage), "--json"])
    assert result.exit_code == 2
    assert "offline mode" in result.output
    assert not result.stdout.lstrip().startswith("{")


def test_s3_usage_scenario_distributed_selective_and_offline(monkeypatch, tmp_path):
    _create_s3_fixture(tmp_path)
    _create_export_fixture(tmp_path, "AmazonEC2")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    directory = tmp_path / "distribution"
    runner = CliRunner()
    exported = runner.invoke(app, ["catalog", "export", str(directory)])
    assert exported.exit_code == 0, exported.output
    manifest = json.loads((directory / "manifest.json").read_text())
    s3_hash = manifest["offers"]["AmazonS3"]["eu-central-1"]["sha256"]
    source = tmp_path / "terraform"
    source.mkdir()
    (source / "main.tf").write_text(
        'resource "aws_s3_bucket" "data" {}\nresource "aws_s3_bucket" "unknown" {}\n'
    )
    usage = tmp_path / "usage.json"
    usage.write_text(json.dumps({"aws_s3_bucket.data": {"standard_storage_gb_month": 150}}))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    requests = []
    with _serve_catalog(directory, requests) as url:
        args = ["estimate", str(source), "--pricing-source", "distributed", "--catalog-url", url,
                "--usage-file", str(usage), "--json"]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        rows = {row["address"]: row for row in json.loads(result.stdout)["resources"]}
        assert rows["aws_s3_bucket.data"]["status"] == "scenario"
        assert rows["aws_s3_bucket.data"]["monthly_usd"] == 2.5
        assert rows["aws_s3_bucket.data"]["catalog_pricing"]["sku"] == "S3SKU"
        assert [tier["quantity"] for tier in rows["aws_s3_bucket.data"]["catalog_pricing"]["tiers"]] == ["100", "50"]
        assert "shared account tiers" in rows["aws_s3_bucket.data"]["reason"]
        assert rows["aws_s3_bucket.unknown"]["monthly_usd"] is None
        assert requests == ["/manifest.json", f"/objects/{s3_hash}.sqlite3"]
        before = list(requests)
        offline = runner.invoke(app, [*args, "--offline"])
        assert offline.exit_code == 0, offline.output
        assert json.loads(offline.stdout)["resources"][0]["monthly_usd"] == 2.5
        assert requests == before


@pytest.mark.parametrize(("usage", "message"), [
    ('{"aws_s3_bucket.data":{"standard_storage_gb_month":-1}}', "standard_storage_gb_month must be between"),
    ('{"aws_s3_bucket.data":{"standard_storage_gb_month":true}}', "standard_storage_gb_month must be a non-negative number"),
    ('{"aws_s3_bucket.data":{"standard_storage_gb_month":3,"requests":4}}', "requires only"),
    ('{"aws_s3_bucket.data":{"standard_storage_gb_month":3},"aws_s3_bucket.data":{"standard_storage_gb_month":4}}',
     "Duplicate usage key"),
    ('{"aws_s3_bucket.missing":{"standard_storage_gb_month":3}}', "Usage addresses not found"),
])
def test_s3_usage_rejects_invalid_or_unmatched_input(monkeypatch, tmp_path, usage, message):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "main.tf").write_text('resource "aws_s3_bucket" "data" {}\n')
    usage_file = tmp_path / "usage.json"
    usage_file.write_text(usage)
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--pricing-source", "aws-regional",
                                     "--offline", "--usage-file", str(usage_file), "--json"])
    assert result.exit_code == 2
    assert message in result.output
    assert not result.stdout.lstrip().startswith("{")


def test_s3_usage_rejects_non_single_resource_and_bundled_catalog(tmp_path):
    (tmp_path / "main.tf").write_text('resource "aws_s3_bucket" "data" { count = 2 }\n')
    usage = tmp_path / "usage.json"
    usage.write_text('{"aws_s3_bucket.data":{"standard_storage_gb_month":0}}')
    runner = CliRunner()
    args = ["estimate", str(tmp_path), "--usage-file", str(usage), "--offline"]
    bundled = runner.invoke(app, args)
    assert bundled.exit_code == 2
    assert "requires --pricing-source" in bundled.output
    regional = runner.invoke(app, [*args, "--pricing-source", "aws-regional"])
    assert regional.exit_code == 2
    assert "requires one resource" in regional.output


def test_s3_usage_regional_offline_and_invalid_tiers(monkeypatch, tmp_path):
    _create_s3_fixture(tmp_path)
    root = tmp_path / "producer" / "optimizemycosts" / "offer-catalog-v2"
    (root / "services.json").write_text(json.dumps({"offers": {"AmazonS3": {"offerCode": "AmazonS3"}}}))
    (root / "regions").mkdir()
    (root / "regions" / "AmazonS3.json").write_text(json.dumps({
        "regions": {"eu-central-1": {"regionCode": "eu-central-1"}}
    }))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    source = tmp_path / "terraform"
    source.mkdir()
    (source / "main.tf").write_text('resource "aws_s3_bucket" "data" {}\n')
    usage = tmp_path / "usage.json"
    usage.write_text('{"aws_s3_bucket.data":{"standard_storage_gb_month":0}}')
    result = CliRunner().invoke(app, ["estimate", str(source), "--pricing-source", "aws-regional",
                                     "--offline", "--usage-file", str(usage), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["resources"][0]["monthly_usd"] == 0

    catalog = OfferCatalog(cache_dir=tmp_path / "producer", offline=True)
    data = catalog.prices("AmazonS3", "eu-central-1", product_family="Storage")
    dimensions = data["products"][0]["terms"]["OnDemand"]["term"]["priceDimensions"]

    class FixtureCatalog:
        def prices(self, *args, **kwargs):
            return data

    assert s3_standard_storage(FixtureCatalog(), "eu-central-1", Decimal(100))[0] == 2.0
    assert s3_standard_storage(FixtureCatalog(), "eu-central-1", Decimal(101))[0] == 2.01
    dimensions["second"]["beginRange"] = "101"
    with pytest.raises(ValueError, match="gaps or overlap"):
        s3_standard_storage(FixtureCatalog(), "eu-central-1", Decimal(150))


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


def test_oci_export_preserves_selectable_shards_and_existing_snapshot(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonEC2")
    _create_export_fixture(tmp_path, "AmazonRDS")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    runner = CliRunner()
    export = tmp_path / "export"
    layout = tmp_path / "oci"
    assert runner.invoke(app, ["catalog", "export", str(export)]).exit_code == 0
    result = runner.invoke(app, ["catalog", "export-oci", str(export), str(layout)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["offers"] == 2
    assert len(list((export / "objects").iterdir())) == 2
    assert json.loads((layout / "oci-layout").read_text()) == {"imageLayoutVersion": "1.0.0"}

    def blob(descriptor):
        digest = descriptor["digest"].removeprefix("sha256:")
        data = (layout / "blobs" / "sha256" / digest).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest
        assert len(data) == descriptor["size"]
        return data

    index = json.loads((layout / "index.json").read_bytes())
    catalog = json.loads(blob(index["manifests"][0]))
    source = json.loads((export / "manifest.json").read_bytes())
    assert len(catalog["manifests"]) == 2
    for service in catalog["manifests"]:
        name = service["annotations"]["io.optimizemycosts.catalog.service"]
        artifact = json.loads(blob(service))
        assert blob(artifact["config"]) == b"{}"
        layer = artifact["layers"][0]
        assert layer["annotations"]["io.optimizemycosts.catalog.region"] == "eu-central-1"
        assert layer["digest"] == "sha256:" + source["offers"][name]["eu-central-1"]["sha256"]
        assert blob(layer).startswith(b"SQLite format 3\x00")

    old_index = (layout / "index.json").read_bytes()
    shard = next((export / "objects").iterdir())
    shard.write_bytes(b"broken")
    failed = runner.invoke(app, ["catalog", "export-oci", str(export), str(layout)])
    assert failed.exit_code == 2
    assert (layout / "index.json").read_bytes() == old_index


@pytest.mark.parametrize("cross_device", [False, True])
def test_temporary_export_is_consumed_without_touching_source_cache(monkeypatch, tmp_path, cross_device):
    _create_export_fixture(tmp_path, "AmazonEC2")
    producer = tmp_path / "producer"
    monkeypatch.setenv("XDG_CACHE_HOME", str(producer))
    export, layout = tmp_path / "temporary-export", tmp_path / "oci"
    result = CliRunner().invoke(app, ["catalog", "export", str(export)])
    assert result.exit_code == 0, result.output
    legacy = tmp_path / "legacy-oci"
    original = CliRunner().invoke(app, ["catalog", "export-oci", str(export), str(legacy)])
    assert original.exit_code == 0, original.output
    manifest = json.loads((export / "manifest.json").read_text())
    digest = manifest["offers"]["AmazonEC2"]["eu-central-1"]["sha256"]
    shard = export / "objects" / f"{digest}.sqlite3"
    original_inode = shard.stat().st_ino
    cache = OfferCatalog(cache_dir=producer).root / "offers" / "AmazonEC2" / "eu-central-1.sqlite3"
    cache_digest = hashlib.sha256(cache.read_bytes()).hexdigest()
    original_replace = os.replace
    attempted_moves = []

    def replace(src, dst):
        if str(src) == str(shard):
            attempted_moves.append((src, dst))
            if cross_device:
                raise OSError(errno.EXDEV, "Cross-device link")
        return original_replace(src, dst)

    monkeypatch.setattr("optimizemycosts.pricing.catalog_oci.os.replace", replace)
    result = _export_oci_catalog(export, layout, consume=True)
    blob = layout / "blobs" / "sha256" / digest
    assert result["offers"] == 1 and len(attempted_moves) == 1
    assert result["digest"] == json.loads(original.stdout)["digest"]
    assert (layout / "index.json").read_bytes() == (legacy / "index.json").read_bytes()
    assert hashlib.sha256(blob.read_bytes()).hexdigest() == digest == cache_digest
    assert cache.is_file()
    assert not shard.exists()
    if cross_device:
        assert blob.stat().st_ino != original_inode
    else:
        assert blob.stat().st_ino == original_inode


def test_consumed_export_rejects_mutation_and_preserves_index(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonRDS")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    runner = CliRunner()
    initial, updated, layout = tmp_path / "initial", tmp_path / "updated", tmp_path / "oci"
    assert runner.invoke(app, ["catalog", "export", str(initial)]).exit_code == 0
    assert runner.invoke(app, ["catalog", "export-oci", str(initial), str(layout)]).exit_code == 0
    old_index = (layout / "index.json").read_bytes()

    _create_export_fixture(tmp_path, "AmazonEC2")
    assert runner.invoke(app, ["catalog", "export", str(updated)]).exit_code == 0
    manifest = json.loads((updated / "manifest.json").read_text())
    digest = manifest["offers"]["AmazonEC2"]["eu-central-1"]["sha256"]
    shard = updated / "objects" / f"{digest}.sqlite3"
    original_replace = os.replace

    def replace(src, dst):
        if str(src) == str(shard):
            with shard.open("ab") as file:
                file.write(b"changed")
        return original_replace(src, dst)

    monkeypatch.setattr("optimizemycosts.pricing.catalog_oci.os.replace", replace)
    with pytest.raises(OfferCatalogError, match="Catalog shard changed during export"):
        _export_oci_catalog(updated, layout, consume=True)
    assert (layout / "index.json").read_bytes() == old_index
    assert not (layout / "blobs" / "sha256" / digest).exists()


def test_prepare_oci_rejects_changed_cache_version_and_preserves_index(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonEC2")
    producer = tmp_path / "producer"
    monkeypatch.setenv("XDG_CACHE_HOME", str(producer))
    runner = CliRunner()
    export, layout = tmp_path / "export", tmp_path / "oci"
    assert runner.invoke(app, ["catalog", "export", str(export)]).exit_code == 0
    assert runner.invoke(app, ["catalog", "export-oci", str(export), str(layout)]).exit_code == 0
    old_index = (layout / "index.json").read_bytes()
    monkeypatch.setattr("optimizemycosts.pricing.catalog_prepare.preload_catalog", lambda *args, **kwargs: {
        "counts": {"error": 0, "not_listed": 0},
        "results": [{
            "offer_code": "AmazonEC2", "region": "eu-central-1",
            "version": "20260203000000", "status": "unchanged",
        }],
    })
    with pytest.raises(OfferCatalogError, match="Cached version changed after AWS index refresh"):
        prepare_oci_catalog(OfferCatalog(cache_dir=producer), layout, ["AmazonEC2"], ["eu-central-1"])
    assert (layout / "index.json").read_bytes() == old_index


def test_oci_export_rejects_overlapping_or_unrelated_output(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonEC2")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    runner = CliRunner()
    export = tmp_path / "export"
    assert runner.invoke(app, ["catalog", "export", str(export)]).exit_code == 0
    overlap = runner.invoke(app, ["catalog", "export-oci", str(export), str(export / "oci")])
    assert overlap.exit_code == 2
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    (unrelated / "important").write_text("keep")
    failed = runner.invoke(app, ["catalog", "export-oci", str(export), str(unrelated)])
    assert failed.exit_code == 2
    assert (unrelated / "important").read_text() == "keep"


def test_oci_export_updates_snapshot_and_keeps_old_blobs(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonEC2")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    runner = CliRunner()
    export, layout = tmp_path / "export", tmp_path / "oci"
    assert runner.invoke(app, ["catalog", "export", str(export)]).exit_code == 0
    first = runner.invoke(app, ["catalog", "export-oci", str(export), str(layout)])
    assert first.exit_code == 0, first.output
    old_digest = json.loads(first.stdout)["digest"].removeprefix("sha256:")
    source = OfferCatalog(cache_dir=tmp_path / "producer").root / "offers" / "AmazonEC2" / "eu-central-1.sqlite3"
    source.unlink()
    _create_export_fixture(tmp_path, "AmazonEC2", price="0.2", version="20260203000000")
    assert runner.invoke(app, ["catalog", "export", str(export)]).exit_code == 0
    second = runner.invoke(app, ["catalog", "export-oci", str(export), str(layout)])
    assert second.exit_code == 0, second.output
    assert json.loads(second.stdout)["digest"] != f"sha256:{old_digest}"
    assert (layout / "blobs" / "sha256" / old_digest).is_file()


def _oci_fixture(monkeypatch, tmp_path):
    _create_export_fixture(tmp_path, "AmazonEC2")
    _create_export_fixture(tmp_path, "AmazonRDS")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    runner = CliRunner()
    export, layout = tmp_path / "export", tmp_path / "oci"
    assert runner.invoke(app, ["catalog", "export", str(export)]).exit_code == 0
    result = runner.invoke(app, ["catalog", "export-oci", str(export), str(layout)])
    assert result.exit_code == 0, result.output
    return layout, json.loads((export / "manifest.json").read_text())


def _oci_response(layout, path):
    prefix = "/v2/test/catalog/"
    if not path.startswith(prefix):
        return None
    endpoint = path.removeprefix(prefix)
    if endpoint == "manifests/latest":
        index = json.loads((layout / "index.json").read_text())
        digest = index["manifests"][0]["digest"].removeprefix("sha256:")
    elif endpoint.startswith(("manifests/sha256:", "blobs/sha256:")):
        digest = endpoint.split("sha256:", 1)[1]
    else:
        return None
    blob = layout / "blobs" / "sha256" / digest
    return blob.read_bytes() if blob.is_file() else None


@contextmanager
def _serve_oci(layout, requests):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            data = _oci_response(layout, self.path)
            self.send_response(200 if data is not None else 404)
            self.end_headers()
            if data is not None:
                self.wfile.write(data)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"oci+http://127.0.0.1:{server.server_port}/test/catalog:latest"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_oci_registry_selective_estimate_and_offline(monkeypatch, tmp_path):
    layout, manifest = _oci_fixture(monkeypatch, tmp_path)
    ec2 = manifest["offers"]["AmazonEC2"]["eu-central-1"]["sha256"]
    rds = manifest["offers"]["AmazonRDS"]["eu-central-1"]["sha256"]
    source = tmp_path / "terraform"
    source.mkdir()
    (source / "main.tf").write_text('resource "aws_instance" "x" { instance_type = "m7i.large" }')
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    runner = CliRunner()
    requests = []
    with _serve_oci(layout, requests) as url:
        args = ["estimate", str(source), "--pricing-source", "distributed", "--catalog-url", url, "--json"]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["resources"][0]["monthly_usd"] == 73.0
        assert len(requests) == 3
        assert requests[0] == "/v2/test/catalog/manifests/latest"
        assert requests[1].startswith("/v2/test/catalog/manifests/sha256:")
        assert requests[2] == f"/v2/test/catalog/blobs/sha256:{ec2}"
        assert all(rds not in request for request in requests)
    result = runner.invoke(app, args + ["--offline"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["resources"][0]["monthly_usd"] == 73.0
    result = runner.invoke(app, [
        "catalog", "prices", "AmazonRDS", "--region", "eu-central-1", "--catalog-url", url, "--offline",
    ])
    assert result.exit_code == 2
    assert "offline" in result.output.lower()


@pytest.mark.parametrize("kind", ["oci", "http"])
def test_batch_estimate_discovers_distributed_regions_and_reuses_cached_shard(monkeypatch, tmp_path, kind):
    _create_s3_fixture(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "producer"))
    runner = CliRunner()
    export, layout = tmp_path / "export", tmp_path / "oci"
    assert runner.invoke(app, ["catalog", "export", str(export)]).exit_code == 0
    if kind == "oci":
        assert runner.invoke(app, ["catalog", "export-oci", str(export), str(layout)]).exit_code == 0
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    batch = tmp_path / "batch.json"
    batch.write_text(json.dumps({"schema_version": 1, "scenarios": [{
        "id": "storage", "offer_code": "AmazonS3", "regions": "all",
        "product_family": "Storage",
        "attributes": {"storageClass": "General Purpose", "volumeType": "Standard", "operation": ""},
        "usage_type_suffix": "TimedStorage-ByteHrs", "unit": "GB-Mo",
        "quantity": 40, "tier_start": 90, "period": "month",
    }]}))
    requests = []
    server = _serve_oci(layout, requests) if kind == "oci" else _serve_catalog(export, requests)
    with server as url:
        args = ["catalog", "batch-estimate", str(batch), "--catalog-url", url]
        result = runner.invoke(app, [*args, "--fetch"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert data["counts"] == {"estimated": 1, "unresolved": 0}
        assert data["results"][0]["scenario"]["component_usd_rounded"] == 0.5
        assert len(requests) == (3 if kind == "oci" else 2)
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["results"][0]["scenario"]["sku"] == "S3SKU"
    assert len(requests) == (3 if kind == "oci" else 2)


def test_oci_registry_rejects_tampered_shard_and_never_falls_back(monkeypatch, tmp_path):
    layout, manifest = _oci_fixture(monkeypatch, tmp_path)
    ec2 = manifest["offers"]["AmazonEC2"]["eu-central-1"]["sha256"]
    (layout / "blobs" / "sha256" / ec2).write_bytes(b"tampered")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    requests = []
    with _serve_oci(layout, requests) as url:
        result = CliRunner().invoke(app, [
            "catalog", "prices", "AmazonEC2", "--region", "eu-central-1", "--catalog-url", url,
        ])
    assert result.exit_code == 2
    assert "SHA-256 mismatch" in result.output
    assert len(requests) == 3


def test_oci_registry_rejects_tampered_service_manifest(monkeypatch, tmp_path):
    layout, _ = _oci_fixture(monkeypatch, tmp_path)
    root = json.loads((layout / "index.json").read_text())
    catalog = json.loads((layout / "blobs" / "sha256" / root["manifests"][0]["digest"][7:]).read_text())
    service = next(
        entry for entry in catalog["manifests"]
        if entry["annotations"]["io.optimizemycosts.catalog.service"] == "AmazonEC2"
    )
    path = layout / "blobs" / "sha256" / service["digest"][7:]
    content = path.read_bytes()
    path.write_bytes(content.replace(b"Amazon", b"Tamper", 1) if b"Amazon" in content else b"x" * len(content))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    requests = []
    with _serve_oci(layout, requests) as url:
        result = CliRunner().invoke(app, [
            "catalog", "prices", "AmazonEC2", "--region", "eu-central-1", "--catalog-url", url,
        ])
    assert result.exit_code == 2
    assert "manifest size or SHA-256 mismatch" in result.output
    assert len(requests) == 2


def test_oci_registry_refreshes_only_updated_service_and_shard(monkeypatch, tmp_path):
    layout, _ = _oci_fixture(monkeypatch, tmp_path)
    producer = tmp_path / "producer"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "consumer"))
    requests = []
    with _serve_oci(layout, requests) as url:
        catalog = RegistryCatalog(url, cache_dir=tmp_path / "client")
        assert catalog.prices("AmazonEC2", "eu-central-1")["products"]
        old_index = catalog.cache_dir / "oci-index.json"
        old = old_index.stat().st_mtime - timedelta(days=2).total_seconds()
        os.utime(old_index, (old, old))
        source = OfferCatalog(cache_dir=producer).root / "offers" / "AmazonEC2" / "eu-central-1.sqlite3"
        source.unlink()
        _create_export_fixture(tmp_path, "AmazonEC2", price="0.2", version="20260203000000")
        monkeypatch.setenv("XDG_CACHE_HOME", str(producer))
        runner = CliRunner()
        assert runner.invoke(app, ["catalog", "export", str(tmp_path / "export")]).exit_code == 0
        assert runner.invoke(app, ["catalog", "export-oci", str(tmp_path / "export"), str(layout)]).exit_code == 0
        refreshed = RegistryCatalog(url, cache_dir=tmp_path / "client")
        result = refreshed.prices("AmazonEC2", "eu-central-1")
        assert result["version"] == "20260203000000"
        assert len(requests) == 6
        assert requests[3] == requests[0]
        assert requests[4] != requests[1]
        assert requests[5] != requests[2]


def test_oci_registry_refresh_reuses_unchanged_shard(monkeypatch, tmp_path):
    layout, _ = _oci_fixture(monkeypatch, tmp_path)
    producer = tmp_path / "producer"
    requests = []
    with _serve_oci(layout, requests) as url:
        catalog = RegistryCatalog(url, cache_dir=tmp_path / "client")
        catalog.prices("AmazonEC2", "eu-central-1")
        old_index = catalog.cache_dir / "oci-index.json"
        old = old_index.stat().st_mtime - timedelta(days=2).total_seconds()
        os.utime(old_index, (old, old))
        source = OfferCatalog(cache_dir=producer).root / "offers" / "AmazonEC2" / "eu-central-1.sqlite3"
        new_time = source.stat().st_mtime + 60
        os.utime(source, (new_time, new_time))
        monkeypatch.setenv("XDG_CACHE_HOME", str(producer))
        runner = CliRunner()
        assert runner.invoke(app, ["catalog", "export", str(tmp_path / "export")]).exit_code == 0
        assert runner.invoke(app, ["catalog", "export-oci", str(tmp_path / "export"), str(layout)]).exit_code == 0
        refreshed = RegistryCatalog(url, cache_dir=tmp_path / "client")
        assert refreshed.prices("AmazonEC2", "eu-central-1")["products"]
        assert len(requests) == 5
        assert requests[3] == requests[0]
        assert requests[4] != requests[1]
        assert sum("/blobs/" in request for request in requests) == 1


def test_oci_registry_anonymous_ghcr_auth_and_redirect(monkeypatch, tmp_path):
    monkeypatch.delenv("OPTIMIZEMYCOSTS_GHCR_USERNAME", raising=False)
    monkeypatch.delenv("OPTIMIZEMYCOSTS_GHCR_TOKEN", raising=False)
    layout, _ = _oci_fixture(monkeypatch, tmp_path)
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.host == "ghcr.io" and request.url.path == "/token":
            assert request.url.params["scope"] == "repository:test/catalog:pull"
            assert "authorization" not in request.headers
            return httpx.Response(200, json={"token": "test-token"})
        if request.url.host == "ghcr.io":
            if "authorization" not in request.headers:
                return httpx.Response(401)
            assert request.headers["authorization"] == "Bearer test-token"
            if request.url.path.startswith("/v2/test/catalog/blobs/"):
                return httpx.Response(307, headers={"location": "https://pkg-containers.githubusercontent.com/blob"})
            data = _oci_response(layout, request.url.path)
            return httpx.Response(200 if data is not None else 404, content=data)
        assert request.url.host == "pkg-containers.githubusercontent.com"
        assert "authorization" not in request.headers
        blob_request = next(r for r in requests if r.url.path.startswith("/v2/test/catalog/blobs/"))
        return httpx.Response(200, content=_oci_response(layout, blob_request.url.path))

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", client.stream)
        catalog = RegistryCatalog("oci+https://ghcr.io/test/catalog:latest", cache_dir=tmp_path / "client")
        result = catalog.prices("AmazonEC2", "eu-central-1")
    assert result["products"]
    assert len([r for r in requests if r.url.path == "/token"]) == 1
    assert len([r for r in requests if r.url.host == "pkg-containers.githubusercontent.com"]) == 1


def test_oci_registry_private_ghcr_auth_is_scoped_and_not_forwarded(monkeypatch, tmp_path):
    layout, manifest = _oci_fixture(monkeypatch, tmp_path)
    monkeypatch.setenv("OPTIMIZEMYCOSTS_GHCR_USERNAME", "ci-user")
    monkeypatch.setenv("OPTIMIZEMYCOSTS_GHCR_TOKEN", "ci-test-token")
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.host == "ghcr.io" and request.url.path == "/token":
            assert request.url.params["scope"] == "repository:test/catalog:pull"
            assert request.headers["authorization"] == "Basic Y2ktdXNlcjpjaS10ZXN0LXRva2Vu"
            return httpx.Response(200, json={"token": "scoped-token"})
        if request.url.host == "ghcr.io":
            if "authorization" not in request.headers:
                return httpx.Response(401)
            assert request.headers["authorization"] == "Bearer scoped-token"
            if "/blobs/" in request.url.path:
                return httpx.Response(307, headers={"location": "https://pkg-containers.githubusercontent.com/blob"})
            return httpx.Response(200, content=_oci_response(layout, request.url.path))
        assert request.url.host == "pkg-containers.githubusercontent.com"
        assert "authorization" not in request.headers
        blob_request = next(r for r in requests if "/blobs/" in r.url.path)
        return httpx.Response(200, content=_oci_response(layout, blob_request.url.path))

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", client.stream)
        catalog = RegistryCatalog("oci+https://ghcr.io/test/catalog:latest", cache_dir=tmp_path / "client")
        assert catalog.prices("AmazonEC2", "eu-central-1")["products"]
        offline = RegistryCatalog("oci+https://ghcr.io/test/catalog:latest", cache_dir=tmp_path / "client", offline=True)
        count = len(requests)
        assert offline.prices("AmazonEC2", "eu-central-1")["products"]
        assert len(requests) == count
    blobs = [r for r in requests if r.url.host == "ghcr.io" and "/blobs/" in r.url.path]
    assert len(blobs) == 1
    assert blobs[0].url.path.endswith(manifest["offers"]["AmazonEC2"]["eu-central-1"]["sha256"])


@pytest.mark.parametrize("configured", ["OPTIMIZEMYCOSTS_GHCR_USERNAME", "OPTIMIZEMYCOSTS_GHCR_TOKEN"])
def test_oci_registry_rejects_incomplete_private_credentials(monkeypatch, tmp_path, configured):
    monkeypatch.delenv("OPTIMIZEMYCOSTS_GHCR_USERNAME", raising=False)
    monkeypatch.delenv("OPTIMIZEMYCOSTS_GHCR_TOKEN", raising=False)
    monkeypatch.setenv(configured, "test-value")
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(401)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", client.stream)
        catalog = RegistryCatalog("oci+https://ghcr.io/test/catalog", cache_dir=tmp_path)
        with pytest.raises(OfferCatalogError, match="Both OPTIMIZEMYCOSTS_GHCR_USERNAME"):
            catalog.prices("AmazonEC2", "eu-central-1")
    assert len(requests) == 1
    assert requests[0].url.path != "/token"


def test_oci_registry_private_auth_failure_does_not_expose_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("OPTIMIZEMYCOSTS_GHCR_USERNAME", "ci-user")
    monkeypatch.setenv("OPTIMIZEMYCOSTS_GHCR_TOKEN", "ci-test-token")
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(401)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", client.stream)
        catalog = RegistryCatalog("oci+https://ghcr.io/test/catalog", cache_dir=tmp_path)
        with pytest.raises(OfferCatalogError) as error:
            catalog.prices("AmazonEC2", "eu-central-1")
    assert "ci-test-token" not in str(error.value)
    assert [request.url.path for request in requests] == ["/v2/test/catalog/manifests/latest", "/token"]


def test_oci_registry_rejects_untrusted_blob_redirect(monkeypatch, tmp_path):
    layout, _ = _oci_fixture(monkeypatch, tmp_path)
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path == "/token":
            return httpx.Response(200, json={"token": "test-token"})
        if "authorization" not in request.headers:
            return httpx.Response(401)
        if "/blobs/" in request.url.path:
            return httpx.Response(307, headers={"location": "https://evil.example/steal"})
        return httpx.Response(200, content=_oci_response(layout, request.url.path))

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", client.stream)
        catalog = RegistryCatalog("oci+https://ghcr.io/test/catalog", cache_dir=tmp_path / "client")
        with pytest.raises(OfferCatalogError, match="Unsupported OCI blob redirect"):
            catalog.prices("AmazonEC2", "eu-central-1")
    assert all(r.url.host == "ghcr.io" for r in requests)


@pytest.mark.parametrize("url", [
    "oci+https://example.com/owner/catalog:latest", "oci+http://example.com/owner/catalog",
    "oci+https://ghcr.io/user/catalog?token=x", "oci+https://u:p@ghcr.io/user/catalog",
    "oci+https://ghcr.io/user/../catalog", "oci+https://ghcr.io/user/catalog:bad%20tag",
])
def test_oci_catalog_rejects_invalid_urls(tmp_path, url):
    result = CliRunner().invoke(app, [
        "catalog", "prices", "AmazonEC2", "--region", "eu-central-1", "--catalog-url", url,
    ])
    assert result.exit_code == 2
    assert "OCI catalog" in result.output


def test_regional_catalog_supports_fixed_fee_and_global_services(monkeypatch, tmp_path):
    region = "eu-north-1"
    offers = {
        ("awskms", region): {
            "offerCode": "awskms",
            "publicationDate": "2026-01-02T00:00:00Z",
            "products": {
                "kms-sku": {
                    "sku": "kms-sku",
                    "productFamily": "Encryption Key",
                    "attributes": {
                        "servicecode": "awskms",
                        "regionCode": region,
                        "usagetype": f"{region}-KMS-Keys",
                    },
                },
            },
            "terms": {
                "OnDemand": {
                    "kms-sku": {
                        "t": {
                            "effectiveDate": "2026-01-01T00:00:00Z",
                            "priceDimensions": {
                                "d": {
                                    "unit": "Keys",
                                    "beginRange": "0",
                                    "endRange": "Inf",
                                    "pricePerUnit": {"USD": "1.00"},
                                }
                            },
                        }
                    }
                }
            },
        },
        ("AmazonMQ", region): {
            "offerCode": "AmazonMQ",
            "publicationDate": "2026-01-02T00:00:00Z",
            "products": {
                "mq-sku": {
                    "sku": "mq-sku",
                    "productFamily": "Broker Instances",
                    "attributes": {
                        "servicecode": "AmazonMQ",
                        "regionCode": region,
                        "instanceType": "m5.large",
                        "brokerEngine": "ActiveMQ",
                        "deploymentOption": "Single-AZ",
                        "locationType": "AWS Region",
                        "operation": "CreateBroker:0001",
                    },
                },
            },
            "terms": {
                "OnDemand": {
                    "mq-sku": {
                        "t": {
                            "effectiveDate": "2026-01-01T00:00:00Z",
                            "priceDimensions": {
                                "d": {
                                    "unit": "Hrs",
                                    "beginRange": "0",
                                    "endRange": "Inf",
                                    "pricePerUnit": {"USD": "0.30"},
                                }
                            },
                        }
                    }
                }
            },
        },
        ("AmazonRoute53", "aws-other"): {
            "offerCode": "AmazonRoute53",
            "publicationDate": "2026-01-02T00:00:00Z",
            "products": {
                "r53-sku": {
                    "sku": "r53-sku",
                    "productFamily": "DNS Zone",
                    "attributes": {
                        "servicecode": "AmazonRoute53",
                        "location": "Any",
                        "usagetype": "HostedZone",
                    },
                },
            },
            "terms": {
                "OnDemand": {
                    "r53-sku": {
                        "t": {
                            "effectiveDate": "2026-01-01T00:00:00Z",
                            "priceDimensions": {
                                "d": {
                                    "unit": "HostedZone",
                                    "beginRange": "0",
                                    "endRange": "25",
                                    "pricePerUnit": {"USD": "0.50"},
                                }
                            },
                        }
                    }
                }
            },
        },
    }
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        parts = url.split("/")
        key = (parts[-4], parts[-2])
        yield _Response(json.dumps(offers[key]).encode())

    monkeypatch.setattr("optimizemycosts.pricing.regional.httpx.stream", stream)
    pricing = RegionalCatalogPricing(region=region, cache_dir=tmp_path)

    kms = pricing.fixed_fee_quote("kms_key", region)
    assert kms is not None and kms.amount == 1.0 and kms.sku == "kms-sku"

    mq = pricing.mq_broker_hourly_quote("mq.m5.large", "ActiveMQ", "SINGLE_INSTANCE", region)
    assert mq is not None and mq.amount == 0.3 and mq.sku == "mq-sku"

    zone = pricing.fixed_fee_quote("route53_hosted_zone", region)
    assert zone is not None and zone.amount == 0.5 and zone.sku == "r53-sku"

    assert pricing.pricing_errors == set()
    assert any("/AmazonRoute53/current/aws-other/index.json" in url for url in calls)


def test_hybrid_public_catalog_falls_back_to_oci_for_unbundled_regions_and_caches_offline(
    monkeypatch, tmp_path
):
    region = "eu-north-1"
    producer = tmp_path / "producer"
    offer = json.loads(_offer(service="AmazonEC2", region=region, price="0.10"))
    offer["version"] = "20261125000000"
    database = OfferCatalog(cache_dir=producer).root / "offers" / "AmazonEC2" / f"{region}.sqlite3"
    database.parent.mkdir(parents=True)
    raw = tmp_path / "ec2.json"
    raw.write_text(json.dumps(offer))
    OfferCatalog._build_database(raw, database, "AmazonEC2", region)

    monkeypatch.setenv("XDG_CACHE_HOME", str(producer))
    export_dir = tmp_path / "export"
    layout_dir = tmp_path / "oci-layout"
    assert CliRunner().invoke(app, ["catalog", "export", str(export_dir)]).exit_code == 0
    _export_oci_catalog(export_dir, layout_dir, consume=False)

    consumer_cache = tmp_path / "consumer-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(consumer_cache))

    oci_requests = []

    def handle_oci(request):
        if request.url.host != "ghcr.io":
            return httpx.Response(404)
        oci_requests.append(request.url.path)
        mapped = request.url.path.replace(
            "/v2/kaanthealien/optimizemycosts-aws-catalog/", "/v2/test/catalog/", 1
        )
        return httpx.Response(200, content=_oci_response(layout_dir, mapped))

    source = tmp_path / "tf"
    source.mkdir()
    (source / "main.tf").write_text(
        """
        provider "aws" { region = "eu-central-1" }
        provider "aws" { alias = "north" region = "eu-north-1" }
        resource "aws_instance" "bundled" { instance_type = "t3.micro" }
        resource "aws_instance" "north" { provider = aws.north instance_type = "m7i.large" }
        """,
        encoding="utf-8",
    )

    with httpx.Client(transport=httpx.MockTransport(handle_oci)) as client:
        monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", client.stream)
        result = CliRunner().invoke(app, ["estimate", str(source), "--fetch", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    by_addr = {row["address"]: row for row in payload["resources"]}
    assert by_addr["aws_instance.bundled"]["status"] == "partial"
    assert by_addr["aws_instance.bundled"]["monthly_usd"] > 0
    assert by_addr["aws_instance.north"]["status"] == "partial"
    assert by_addr["aws_instance.north"]["monthly_usd"] == 73.0
    assert oci_requests, "unbundled region should fetch from the default OCI catalog"

    # Now run completely offline with --region eu-north-1: uses the cached OCI shard without network.
    def no_network(*args, **kwargs):
        raise AssertionError("offline mode must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", no_network)
    north_only = tmp_path / "tf-north"
    north_only.mkdir()
    (north_only / "main.tf").write_text('resource "aws_instance" "north" { instance_type = "m7i.large" }')
    offline_result = CliRunner().invoke(
        app, ["estimate", str(north_only), "--region", "eu-north-1", "--offline", "--json"]
    )
    assert offline_result.exit_code == 0, offline_result.output
    offline_payload = json.loads(offline_result.stdout)
    assert offline_payload["resources"][0]["monthly_usd"] == 73.0


def test_hybrid_public_catalog_handles_unreachable_oci_gracefully(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    @contextmanager
    def failing_stream(*args, **kwargs):
        raise httpx.ConnectError("network down")
        yield

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", failing_stream)
    monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", failing_stream)

    source = tmp_path / "tf"
    source.mkdir()
    (source / "main.tf").write_text('resource "aws_instance" "north" { instance_type = "m7i.large" }')

    result = CliRunner().invoke(
        app, ["estimate", str(source), "--region", "eu-north-1", "--fetch", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    row = payload["resources"][0]
    assert row["status"] == "unknown"
    assert row["monthly_usd"] is None
    assert "eu-north-1 is not in the bundled catalog" in row["reason"]
    assert "OCI catalog" in row["reason"]
    assert "OCI catalog fallback warnings" in payload["pricing_note"]


def test_default_mode_makes_zero_network_calls_without_fetch_or_consent(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    def no_network(*args, **kwargs):
        raise AssertionError("default mode must not access the network without --fetch or TTY consent")

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", no_network)
    monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", no_network)

    source = tmp_path / "tf"
    source.mkdir()
    (source / "main.tf").write_text(
        """
        provider "aws" { region = "eu-central-1" }
        provider "aws" { alias = "north" region = "eu-north-1" }
        resource "aws_instance" "bundled" { instance_type = "t3.micro" }
        resource "aws_instance" "north" { provider = aws.north instance_type = "m7i.large" }
        """,
        encoding="utf-8",
    )

    result = CliRunner().invoke(app, ["estimate", str(source), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    by_addr = {row["address"]: row for row in payload["resources"]}
    assert by_addr["aws_instance.bundled"]["status"] == "partial"
    assert by_addr["aws_instance.bundled"]["monthly_usd"] > 0
    assert by_addr["aws_instance.north"]["status"] == "unknown"
    assert "--fetch" in by_addr["aws_instance.north"]["reason"]
    assert "AmazonEC2/eu-north-1" in payload["pricing_note"]
    assert "--fetch" in payload["pricing_note"]

    terminal = CliRunner().invoke(app, ["estimate", str(source)])
    assert terminal.exit_code == 0, terminal.output
    assert "Hint:" in terminal.output
    assert "--fetch" in terminal.output
    assert terminal.output.index("Hint:") < terminal.output.index("Notes")

    conflict = CliRunner().invoke(app, ["estimate", str(source), "--offline", "--fetch"])
    assert conflict.exit_code == 2
    assert "Cannot combine --offline with --fetch" in conflict.output


def test_hybrid_interactive_consent_applies_to_unbundled_regions_and_missing_services(
    monkeypatch, tmp_path
):
    region = "eu-north-1"
    producer = tmp_path / "producer"
    offer = json.loads(_offer(service="AmazonEC2", region=region, price="0.10"))
    offer["version"] = "20261125000000"
    database = OfferCatalog(cache_dir=producer).root / "offers" / "AmazonEC2" / f"{region}.sqlite3"
    database.parent.mkdir(parents=True)
    raw = tmp_path / "ec2.json"
    raw.write_text(json.dumps(offer))
    OfferCatalog._build_database(raw, database, "AmazonEC2", region)

    # Also build an AmazonMQ shard in eu-central-1 to test missing-service fallback inside a bundled region.
    mq_offer = {
        "offerCode": "AmazonMQ",
        "version": "20261125000000",
        "publicationDate": "2026-01-02T00:00:00Z",
        "products": {
            "mq-sku": {
                "sku": "mq-sku",
                "productFamily": "Broker Instances",
                "attributes": {
                    "servicecode": "AmazonMQ",
                    "regionCode": "eu-central-1",
                    "instanceType": "m5.large",
                    "brokerEngine": "ActiveMQ",
                    "deploymentOption": "Single-AZ",
                    "locationType": "AWS Region",
                    "operation": "CreateBroker:0001",
                },
            },
        },
        "terms": {
            "OnDemand": {
                "mq-sku": {
                    "t": {
                        "effectiveDate": "2026-01-01T00:00:00Z",
                        "priceDimensions": {
                            "d": {
                                "unit": "Hrs",
                                "beginRange": "0",
                                "endRange": "Inf",
                                "pricePerUnit": {"USD": "0.30"},
                            }
                        },
                    }
                }
            }
        },
    }
    mq_db = OfferCatalog(cache_dir=producer).root / "offers" / "AmazonMQ" / "eu-central-1.sqlite3"
    mq_db.parent.mkdir(parents=True)
    mq_raw = tmp_path / "mq.json"
    mq_raw.write_text(json.dumps(mq_offer))
    OfferCatalog._build_database(mq_raw, mq_db, "AmazonMQ", "eu-central-1")

    monkeypatch.setenv("XDG_CACHE_HOME", str(producer))
    export_dir = tmp_path / "export"
    layout_dir = tmp_path / "oci-layout"
    assert CliRunner().invoke(app, ["catalog", "export", str(export_dir)]).exit_code == 0
    _export_oci_catalog(export_dir, layout_dir, consume=False)

    def handle_oci(request):
        mapped = request.url.path.replace(
            "/v2/kaanthealien/optimizemycosts-aws-catalog/", "/v2/test/catalog/", 1
        )
        return httpx.Response(200, content=_oci_response(layout_dir, mapped))

    prompted: list[tuple[str, str]] = []
    # 1) Denied consent -> zero network, returns None.
    with httpx.Client(transport=httpx.MockTransport(handle_oci)) as client:
        monkeypatch.setattr("optimizemycosts.pricing.catalog_registry.httpx.stream", client.stream)
        denied = HybridCatalogPricing(
            region="eu-central-1",
            cache_dir=tmp_path / "denied-cache",
            confirm_fetch=lambda svc, loc: (prompted.append((svc, loc)) or False),
        )
        assert denied.on_demand_hourly_quote("m7i.large", region) is None
        assert prompted == [("AmazonEC2", "eu-north-1")]
        assert ("AmazonEC2", "eu-north-1") in denied.fetch_required

        # 2) Approved consent -> downloads both unbundled region AND a service absent from bundled catalog.
        approved_prompts: list[tuple[str, str]] = []
        approved = HybridCatalogPricing(
            region="eu-central-1",
            cache_dir=tmp_path / "approved-cache",
            confirm_fetch=lambda svc, loc: (approved_prompts.append((svc, loc)) or True),
        )
        assert approved.available()
        # Strip mq_broker rows from the in-memory bundled snapshot to simulate a missing service.
        approved._catalog["prices"] = [
            row for row in approved._catalog["prices"] if row.get("kind") != "mq_broker"
        ]
        approved._bundled_coverage = None

        ec2_quote = approved.on_demand_hourly_quote("m7i.large", region)
        assert ec2_quote is not None and ec2_quote.amount == 0.1
        mq_quote = approved.mq_broker_hourly_quote("mq.m5.large", "ActiveMQ", "SINGLE_INSTANCE", "eu-central-1")
        assert mq_quote is not None and mq_quote.amount == 0.3
        assert approved_prompts == [("AmazonEC2", "eu-north-1"), ("AmazonMQ", "eu-central-1")]


def test_distributed_pricing_source_defaults_to_official_oci_catalog(tmp_path, monkeypatch):
    from optimizemycosts.cli import _build_pricing

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    pricing = _build_pricing("distributed", "eu-central-1", True, None)
    assert isinstance(pricing, DistributedCatalogPricing)
    assert pricing.distribution.repository == "kaanthealien/optimizemycosts-aws-catalog"
    assert DEFAULT_DISTRIBUTED_CATALOG_URL.startswith("oci+https://ghcr.io/")

    hybrid = _build_pricing("public", "eu-central-1", True, None)
    assert isinstance(hybrid, HybridCatalogPricing)
    assert hybrid.distributed_catalog_url == DEFAULT_DISTRIBUTED_CATALOG_URL

import json
import os
import threading
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.catalog_preload import preload_catalog
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError


REGION = "eu-central-1"
SERVICES = ("AmazonQuickSight", "AmazonS3", "AmazonES", "AWSELB", "AWSLambda", "AmazonCloudWatch")


def _indexes(service):
    return {
        "publicationDate": "2026-01-02T00:00:00Z",
        "regions": {REGION: {"regionCode": REGION}},
    }


def _offer(service):
    return {
        "offerCode": service,
        "version": "20260102000000",
        "publicationDate": "2026-01-02T00:00:00Z",
        "products": {
            "SKU1": {
                "sku": "SKU1",
                "productFamily": "Business Analytics",
                "attributes": {"regionCode": REGION, "group": "Reader"},
            },
            "SKU2": {
                "sku": "SKU2",
                "productFamily": "Business Analytics",
                "attributes": {"regionCode": REGION, "group": "Author"},
            },
        },
        "terms": {
            "OnDemand": {
                "SKU1": {
                    "term": {"priceDimensions": {
                        "first": {
                            "unit": "Requests", "beginRange": "0", "endRange": "100",
                            "pricePerUnit": {"USD": "0.0100000000"},
                        },
                        "second": {
                            "unit": "Requests", "beginRange": "100", "endRange": "Inf",
                            "pricePerUnit": {"USD": "0.0050000000"},
                        },
                    }}
                },
                "SKU2": {"term": {"priceDimensions": {}}},
            },
            "Reserved": {
                "SKU1": {"reserved-term": {"termAttributes": {"LeaseContractLength": "1yr"}}}
            },
        },
    }


class _Response:
    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        pass

    def iter_bytes(self):
        yield self.content


def _mock_aws(monkeypatch, calls, *, broken_offer=False):
    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        if url.endswith("/aws/index.json"):
            payload = {
                "publicationDate": "2026-01-01T00:00:00Z",
                "offers": {code: {"offerCode": code} for code in SERVICES},
            }
        elif url.endswith("/region_index.json"):
            payload = _indexes(url.split("/")[-3])
        else:
            payload = _offer(url.split("/")[-4])
        encoded = json.dumps(payload).encode()
        yield _Response(encoded[:-1] if broken_offer and "/eu-central-1/index.json" in url else encoded)

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", stream)


def test_generic_catalog_preserves_tiers_terms_and_offline_cache(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    catalog = OfferCatalog(cache_dir=tmp_path)
    first = catalog.prices("AmazonQuickSight", REGION, limit=1)
    assert first["next_offset"] == 1
    assert first["products"][0]["product"]["sku"] == "SKU1"
    terms = first["products"][0]["terms"]
    dimensions = terms["OnDemand"]["term"]["priceDimensions"]
    assert dimensions["first"]["endRange"] == "100"
    assert dimensions["second"]["pricePerUnit"]["USD"] == "0.0050000000"
    assert terms["Reserved"]["reserved-term"]["termAttributes"]["LeaseContractLength"] == "1yr"
    assert len(calls) == 3

    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline cache reuse must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", unexpected_network)
    offline = OfferCatalog(cache_dir=tmp_path, offline=True)
    second = offline.prices(
        "AmazonQuickSight", REGION, product_family="Business Analytics",
        attributes={"group": "Author"}, limit=1,
    )
    assert second["products"][0]["product"]["sku"] == "SKU2"
    assert second["next_offset"] is None
    assert len(calls) == 3


def test_catalog_rejects_missing_invalid_and_unsupported_without_offer_request(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    catalog = OfferCatalog(cache_dir=tmp_path)
    with pytest.raises(OfferCatalogError, match="Invalid AWS offer code"):
        catalog.prices("../AmazonS3", REGION)
    with pytest.raises(OfferCatalogError, match="not in the service index"):
        catalog.prices("UnknownService", REGION)
    with pytest.raises(OfferCatalogError, match="does not list"):
        catalog.prices("AmazonS3", "us-west-2")
    assert len(calls) == 2
    with pytest.raises(OfferCatalogError, match="Invalid product attribute"):
        catalog.prices("AmazonS3", REGION, attributes={"group') OR 1=1 --": "x"})
    assert len(calls) == 2
    with pytest.raises(OfferCatalogError, match="offline"):
        OfferCatalog(cache_dir=tmp_path, offline=True).prices("AmazonS3", REGION)


def test_truncated_download_never_replaces_stale_offer(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    catalog = OfferCatalog(cache_dir=tmp_path)
    assert catalog.prices("AmazonQuickSight", REGION)["products"]
    path = catalog.root / "offers" / "AmazonQuickSight" / f"{REGION}.sqlite3"
    old = path.stat().st_mtime - timedelta(days=2).total_seconds()
    os.utime(path, (old, old))
    _mock_aws(monkeypatch, calls, broken_offer=True)
    result = OfferCatalog(cache_dir=tmp_path).prices("AmazonQuickSight", REGION)
    assert result["products"]
    assert any("using stale cache" in warning for warning in result["warnings"])
    assert path.stat().st_mtime == old
    assert not list(path.parent.glob("tmp*"))


def test_inventory_fetches_unique_candidates_only_and_reports_unresolved(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tf").write_text("""
        resource "aws_s3_bucket" "first" {}
        resource "aws_s3_bucket" "second" {}
        resource "aws_quicksight_analysis" "report" {}
        resource "aws_opensearch_domain" "search" {}
        resource "aws_lambda_function" "function" {}
        resource "aws_cloudwatch_log_group" "logs" {}
        resource "aws_unknown_service" "unresolved" {}
        resource "aws_s3_bucket" "provider_alias" { provider = aws.other }
        resource "aws_s3_bucket" "zero" { count = 0 }
        resource "aws_s3_bucket" "dynamic" { count = var.count }
        module "remote" { source = "./elsewhere" }
    """)
    result = CliRunner().invoke(app, ["catalog", "inventory", str(source), "--fetch"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    rows = {r["address"]: r for r in payload["resources"]}
    assert rows["aws_quicksight_analysis.report"]["offer_candidates"] == ["AmazonQuickSight"]
    assert rows["aws_quicksight_analysis.report"]["mapping"] == "name-candidate"
    assert rows["aws_opensearch_domain.search"]["mapping"] == "modeled"
    assert rows["aws_opensearch_domain.search"]["offer_candidates"] == ["AmazonES"]
    assert rows["aws_lambda_function.function"]["offer_candidates"] == ["AWSLambda"]
    assert rows["aws_cloudwatch_log_group.logs"]["offer_candidates"] == ["AmazonCloudWatch"]
    assert rows["aws_s3_bucket.first"]["mapping"] == "related"
    assert rows["aws_unknown_service.unresolved"]["mapping"] == "unresolved"
    assert rows["aws_s3_bucket.provider_alias"]["fetch_skipped_reason"]
    assert rows["aws_s3_bucket.zero"]["fetch_skipped_reason"]
    assert rows["aws_s3_bucket.dynamic"]["fetch_skipped_reason"]
    assert {row["offer_code"] for row in payload["offers"]} == {
        "AmazonS3", "AmazonQuickSight", "AmazonES", "AWSLambda", "AmazonCloudWatch",
    }
    offer_calls = [url for url in calls if f"/{REGION}/index.json" in url]
    assert len(offer_calls) == 5
    assert any("not cost estimates" in warning for warning in payload["warnings"])

    result = CliRunner().invoke(app, [
        "catalog", "inventory", str(source), "--fetch",
        "--map", "aws_opensearch_domain=AmazonS3",
    ])
    assert result.exit_code == 0, result.output
    rows = {r["address"]: r for r in json.loads(result.output)["resources"]}
    assert rows["aws_opensearch_domain.search"]["mapping"] == "explicit"
    assert rows["aws_opensearch_domain.search"]["offer_candidates"] == ["AmazonS3"]
    assert sum("/AmazonES/current/" in url and f"/{REGION}/index.json" in url for url in calls) == 1


def test_plan_inventory_handles_modules_and_unknown_regions_without_leaking_values(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({
        "format_version": "1.2",
        "resource_changes": [
            {
                "mode": "managed", "type": "aws_quicksight_analysis",
                "address": "module.analytics.aws_quicksight_analysis.report",
                "change": {
                    "actions": ["create"], "before": None,
                    "after": {"region": REGION, "private": "do-not-export"},
                },
            },
            {
                "mode": "managed", "type": "aws_s3_bucket", "address": "aws_s3_bucket.unknown",
                "change": {
                    "actions": ["create"], "before": None,
                    "after": {"region": REGION}, "after_unknown": {"region": True},
                },
            },
            {
                "mode": "managed", "type": "aws_opensearch_domain",
                "address": "module.search.aws_opensearch_domain.domain",
                "change": {
                    "actions": ["create"], "before": None, "after": {"region": REGION},
                },
            },
        ],
    }))
    result = CliRunner().invoke(app, ["catalog", "inventory", str(plan), "--plan", "--fetch"])
    assert result.exit_code == 0, result.output
    assert "do-not-export" not in result.output
    payload = json.loads(result.output)
    rows = {r["address"]: r for r in payload["resources"]}
    assert rows["module.analytics.aws_quicksight_analysis.report"]["offer_candidates"] == ["AmazonQuickSight"]
    assert rows["module.search.aws_opensearch_domain.domain"]["mapping"] == "modeled"
    assert rows["module.search.aws_opensearch_domain.domain"]["offer_candidates"] == ["AmazonES"]
    assert rows["aws_s3_bucket.unknown"]["fetch_skipped_reason"] == "Resource region is unknown."
    assert [offer["offer_code"] for offer in payload["offers"]] == ["AmazonES", "AmazonQuickSight"]
    assert not any("/AmazonS3/" in url for url in calls)


def test_plan_inventory_deduplicates_and_reports_fetch_failure(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"resource_changes": [
        {
            "mode": "managed", "type": "aws_quicksight_analysis", "address": f"module.m.aws_quicksight_analysis.{name}",
            "change": {"actions": [action], "before": {"region": REGION}, "after": after},
        }
        for name, action, after in (
            ("unchanged", "no-op", {"region": REGION}), ("deleted", "delete", None)
        )
    ] + [
        {
            "mode": "managed", "type": "aws_s3_bucket", "address": "aws_s3_bucket.moved",
            "change": {"actions": ["update"], "before": {"region": REGION}, "after": {"region": "us-east-1"}},
        },
        {
            "mode": "managed", "type": "aws_s3_bucket", "address": "aws_s3_bucket.unsupported",
            "change": {"actions": ["create"], "before": None, "after": {"region": "us-east-1"}},
        },
    ]}))
    result = CliRunner().invoke(app, ["catalog", "inventory", str(plan), "--plan", "--fetch"])
    assert result.exit_code == 2, result.output
    payload = json.loads(result.output)
    rows = {r["address"]: r for r in payload["resources"]}
    assert rows["aws_s3_bucket.moved"]["fetch_skipped_reason"] == "Resource region changes across the plan."
    assert {(offer["offer_code"], offer["status"]) for offer in payload["offers"]} == {
        ("AmazonQuickSight", "cached"), ("AmazonS3", "error"),
    }
    assert sum("/AmazonQuickSight/current/" in url and f"/{REGION}/index.json" in url for url in calls) == 1
    assert not any("/AmazonS3/current/us-east-1/index.json" in url for url in calls)


def test_catalog_cli_search_regions_prices_and_offline_errors(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    runner = CliRunner()
    result = runner.invoke(app, ["catalog", "services", "--search", "quick sight"])
    assert result.exit_code == 0
    assert json.loads(result.output)["offer_codes"] == ["AmazonQuickSight"]
    result = runner.invoke(app, ["catalog", "regions", "AmazonQuickSight"])
    assert result.exit_code == 0
    assert json.loads(result.output)["regions"] == [REGION]
    result = runner.invoke(app, [
        "catalog", "prices", "AmazonQuickSight", "--region", REGION, "--attribute", "group=Author",
    ])
    assert result.exit_code == 0
    assert json.loads(result.output)["products"][0]["product"]["sku"] == "SKU2"
    result = runner.invoke(app, ["catalog", "prices", "AmazonS3", "--region", REGION, "--offline"])
    assert result.exit_code == 2
    assert "offline" in result.output
    assert len(calls) == 3


def test_index_refresh_failure_is_visible(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    catalog = OfferCatalog(cache_dir=tmp_path)
    catalog.services()
    path = catalog.root / "services.json"
    old = path.stat().st_mtime - timedelta(days=2).total_seconds()
    os.utime(path, (old, old))

    @contextmanager
    def failed(*args, **kwargs):
        raise httpx.ConnectError("network unavailable")
        yield

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", failed)
    catalog = OfferCatalog(cache_dir=tmp_path)
    assert "AmazonQuickSight" in catalog.services()["offers"]
    assert any("using stale cache" in warning for warning in catalog.warnings)


def test_preload_selects_versions_resumes_and_preserves_offline_terms(monkeypatch, tmp_path):
    calls = []
    version = ["20260102000000"]
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.time.sleep", lambda _: None)

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        if url.endswith("/aws/index.json"):
            payload = {"offers": {code: {"offerCode": code} for code in ("AmazonS3", "AmazonQuickSight")}}
        elif url.endswith("/region_index.json"):
            service = url.split("/")[-3]
            payload = {"regions": {
                REGION: {
                    "regionCode": REGION,
                    "currentVersionUrl": f"/offers/v1.0/aws/{service}/{version[0]}/{REGION}/index.json",
                }
            }}
        else:
            service = url.split("/")[-4]
            payload = _offer(service)
            payload["version"] = version[0]
        yield _Response(json.dumps(payload).encode())

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", stream)
    runner = CliRunner()
    args = ["catalog", "preload", "--all-services", "--all-regions"]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert json.loads(first.stdout)["counts"] == {"downloaded": 2, "unchanged": 0, "not_listed": 0, "error": 0}
    assert len(calls) == 5
    second = runner.invoke(app, args)
    assert second.exit_code == 0, second.output
    assert json.loads(second.stdout)["counts"]["unchanged"] == 2
    assert len(calls) == 8
    version[0] = "20260203000000"
    third = runner.invoke(app, ["catalog", "preload", "--service", "AmazonS3", "--region", REGION])
    assert third.exit_code == 0, third.output
    assert json.loads(third.stdout)["counts"]["downloaded"] == 1
    assert len(calls) == 11

    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline query must not use the network")

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", unexpected_network)
    cached = OfferCatalog(cache_dir=tmp_path, offline=True).prices("AmazonS3", REGION, sku="SKU1")
    assert cached["version"] == version[0]
    assert cached["products"][0]["terms"]["Reserved"]
    assert cached["products"][0]["terms"]["OnDemand"]["term"]["priceDimensions"]["second"]["beginRange"] == "100"


def test_parallel_preload_reports_failures_and_progress_on_caller_thread(tmp_path):
    barrier = threading.Barrier(2, timeout=5)
    caller_thread = threading.get_ident()
    progress = []

    class Catalog(OfferCatalog):
        def services(self, *, refresh=False):
            return {"offers": {"AmazonS3": {"offerCode": "AmazonS3"}}}

        def regions(self, service, *, refresh=False):
            return {"regions": {
                region: {
                    "regionCode": region,
                    "currentVersionUrl": f"/offers/v1.0/aws/AmazonS3/20260102000000/{region}/index.json",
                }
                for region in ("eu-central-1", "us-east-1")
            }}

        def fetch(self, service, region, *, version=None):
            barrier.wait()
            if region == "us-east-1":
                raise OfferCatalogError("test failure")
            return self.root / "offer", {"publicationDate": "2026-01-02T00:00:00Z"}

    catalog = Catalog(cache_dir=tmp_path)
    result = preload_catalog(
        catalog, ["AmazonS3"], ["us-east-1", "eu-central-1", "us-east-1"], workers=2,
        progress=lambda row: progress.append((threading.get_ident(), row)),
    )
    assert result["counts"] == {"downloaded": 1, "unchanged": 0, "not_listed": 0, "error": 1}
    assert [row["region"] for row in result["results"]] == ["eu-central-1", "us-east-1"]
    assert result["results"][1]["error"] == "test failure"
    assert all(thread == caller_thread for thread, _ in progress)
    assert [row for _, row in progress] == result["results"]


@pytest.mark.parametrize("workers", [0, 9, True])
def test_preload_rejects_invalid_worker_count_before_network(monkeypatch, tmp_path, workers):
    calls = []
    _mock_aws(monkeypatch, calls)
    with pytest.raises(OfferCatalogError, match="between 1 and 8"):
        preload_catalog(OfferCatalog(cache_dir=tmp_path), None, None, workers=workers)
    assert calls == []


def test_preload_reports_failures_and_does_not_replace_old_versions(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.time.sleep", lambda _: None)
    state = {"version": "20260102000000", "fail": False}
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        if url.endswith("/aws/index.json"):
            payload = {"offers": {"AmazonS3": {"offerCode": "AmazonS3"}}}
        elif url.endswith("/region_index.json"):
            payload = {"regions": {REGION: {
                "regionCode": REGION,
                "currentVersionUrl": f"/offers/v1.0/aws/AmazonS3/{state['version']}/{REGION}/index.json",
            }}}
        else:
            if state["fail"]:
                raise httpx.ConnectError("network down")
            payload = _offer("AmazonS3")
            payload["version"] = state["version"]
        yield _Response(json.dumps(payload).encode())

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", stream)
    runner = CliRunner()
    args = ["catalog", "preload", "--service", "AmazonS3", "--region", REGION]
    assert runner.invoke(app, args).exit_code == 0
    state.update(version="20260203000000", fail=True)
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["counts"]["error"] == 1
    assert len([url for url in calls if "20260203000000" in url]) == 3
    cached_path = tmp_path / "optimizemycosts" / "offer-catalog-v2" / "offers" / "AmazonS3" / f"{REGION}.sqlite3"
    assert OfferCatalog._cache_metadata(cached_path, "AmazonS3", REGION)["version"] == "20260102000000"
    assert not list(cached_path.parent.glob("tmp*"))

    missing = runner.invoke(app, ["catalog", "preload", "--service", "AmazonS3", "--region", "us-west-2"])
    assert missing.exit_code == 2
    assert json.loads(missing.stdout)["counts"]["not_listed"] == 1
    assert runner.invoke(app, ["catalog", "preload", "--all-services"]).exit_code == 2
    assert runner.invoke(app, ["catalog", "preload", "--all-services", "--service", "AmazonS3", "--all-regions"]).exit_code == 2


def test_preload_retries_partial_download_and_rejects_untrusted_version_url(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.time.sleep", lambda _: None)
    calls = []
    malicious = [False]

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        if url.endswith("/aws/index.json"):
            payload = {"offers": {"AmazonS3": {"offerCode": "AmazonS3"}}}
        elif url.endswith("/region_index.json"):
            path = (
                "https://example.invalid/offer.json" if malicious[0] else
                f"/offers/v1.0/aws/AmazonS3/20260102000000/{REGION}/index.json"
            )
            payload = {"regions": {REGION: {"regionCode": REGION, "currentVersionUrl": path}}}
        else:
            if sum("20260102000000" in call for call in calls) == 1:
                class InterruptedResponse(_Response):
                    def iter_bytes(self):
                        yield b'{"incomplete":'
                        raise httpx.ReadError("interrupted")
                yield InterruptedResponse(b"")
                return
            payload = _offer("AmazonS3")
        yield _Response(json.dumps(payload).encode())

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", stream)
    args = ["catalog", "preload", "--service", "AmazonS3", "--region", REGION]
    runner = CliRunner()
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert sum("20260102000000" in call for call in calls) == 2
    malicious[0] = True
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert "Invalid or missing versioned URL" in result.stdout
    assert not any("example.invalid" in url for url in calls)


def test_prepare_oci_reuses_versions_excludes_unlisted_and_preserves_snapshot(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.time.sleep", lambda _: None)
    state = {
        "services": ["AmazonS3", "AmazonQuickSight", "AWSSupplyChain"],
        "version": "20260102000000",
        "fail": False,
    }
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        if url.endswith("/aws/index.json"):
            payload = {"offers": {code: {"offerCode": code} for code in state["services"]}}
        elif url.endswith("/region_index.json"):
            service = url.split("/")[-3]
            locations = {} if service == "AWSSupplyChain" else {REGION: {
                "regionCode": REGION,
                "currentVersionUrl": f"/offers/v1.0/aws/{service}/{state['version']}/{REGION}/index.json",
            }}
            payload = {"regions": locations}
        else:
            if state["fail"]:
                raise httpx.ConnectError("network down")
            service = url.split("/")[-4]
            payload = _offer(service)
            payload["version"] = state["version"]
        yield _Response(json.dumps(payload).encode())

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", stream)
    original_replace = os.replace
    moved_shards = []

    def replace(src, dst):
        if Path(src).parent.name == "objects" and Path(dst).parent.name == "sha256":
            moved_shards.append((src, dst))
        return original_replace(src, dst)

    monkeypatch.setattr("optimizemycosts.pricing.catalog_oci.os.replace", replace)
    output = tmp_path / "oci"
    args = ["catalog", "prepare-oci", str(output), "--all-services", "--all-regions", "--workers", "2"]
    runner = CliRunner()
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    report = json.loads(first.stdout)
    assert report["preload"]["counts"]["downloaded"] == 2
    assert report["preload"]["counts"]["empty"] == 1
    assert report["oci"]["offers"] == 2
    assert len(moved_shards) == 2
    assert len([url for url in calls if f"/{REGION}/index.json" in url]) == 2

    state["services"].remove("AmazonQuickSight")
    second = runner.invoke(app, args)
    assert second.exit_code == 0, second.output
    report = json.loads(second.stdout)
    assert report["preload"]["counts"]["unchanged"] == 1
    assert report["oci"]["offers"] == 1
    assert len([url for url in calls if f"/{REGION}/index.json" in url]) == 2
    index = json.loads((output / "index.json").read_bytes())
    catalog = json.loads((output / "blobs" / "sha256" / index["manifests"][0]["digest"][7:]).read_bytes())
    assert [row["annotations"]["io.optimizemycosts.catalog.service"] for row in catalog["manifests"]] == ["AmazonS3"]
    old_index = (output / "index.json").read_bytes()

    state.update(version="20260203000000", fail=True)
    failed = runner.invoke(app, args)
    assert failed.exit_code == 2
    report = json.loads(failed.stdout)
    assert report["oci"] is None
    assert report["preload"]["counts"]["error"] == 1
    assert (output / "index.json").read_bytes() == old_index
    assert not list(tmp_path.glob("omc-catalog-export-*"))

    state["fail"] = False
    resumed = runner.invoke(app, args)
    assert resumed.exit_code == 0, resumed.output
    assert json.loads(resumed.stdout)["preload"]["counts"]["downloaded"] == 1
    assert (output / "index.json").read_bytes() != old_index


def test_parallel_prepare_preserves_snapshot_after_partial_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.time.sleep", lambda _: None)
    state = {"version": "20260102000000", "fail": False}
    barrier = threading.Barrier(2, timeout=5)

    @contextmanager
    def stream(method, url, **kwargs):
        if url.endswith("/aws/index.json"):
            payload = {"offers": {"AmazonS3": {"offerCode": "AmazonS3"}}}
        elif url.endswith("/region_index.json"):
            payload = {"regions": {
                region: {
                    "regionCode": region,
                    "currentVersionUrl": f"/offers/v1.0/aws/AmazonS3/{state['version']}/{region}/index.json",
                }
                for region in ("eu-central-1", "us-east-1")
            }}
        else:
            if state["fail"]:
                barrier.wait()
                if "/us-east-1/" in url:
                    yield _Response(b'{"truncated":')
                    return
            payload = _offer("AmazonS3")
            payload["version"] = state["version"]
        yield _Response(json.dumps(payload).encode())

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", stream)
    output = tmp_path / "oci"
    args = [
        "catalog", "prepare-oci", str(output), "--service", "AmazonS3", "--all-regions", "--workers", "2",
    ]
    runner = CliRunner()
    assert runner.invoke(app, args).exit_code == 0
    old_index = (output / "index.json").read_bytes()
    state.update(version="20260203000000", fail=True)
    failed = runner.invoke(app, args)
    assert failed.exit_code == 2, failed.output
    result = json.loads(failed.stdout)
    assert result["oci"] is None
    assert result["preload"]["counts"]["downloaded"] == 1
    assert result["preload"]["counts"]["error"] == 1
    assert (output / "index.json").read_bytes() == old_index
    root = OfferCatalog(cache_dir=tmp_path / "cache").root / "offers" / "AmazonS3"
    assert OfferCatalog._cache_metadata(root / "eu-central-1.sqlite3", "AmazonS3", "eu-central-1")["version"] == state["version"]
    assert OfferCatalog._cache_metadata(root / "us-east-1.sqlite3", "AmazonS3", "us-east-1")["version"] == "20260102000000"


def test_prepare_oci_rejects_invalid_destination_before_network(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    output = tmp_path / "important"
    output.mkdir()
    (output / "keep").write_text("unchanged")
    result = CliRunner().invoke(app, [
        "catalog", "prepare-oci", str(output), "--all-services", "--all-regions",
    ])
    assert result.exit_code == 2
    assert calls == []
    assert (output / "keep").read_text() == "unchanged"

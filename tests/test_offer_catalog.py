import copy
import json
import os
import threading
from contextlib import contextmanager
from decimal import Decimal
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.catalog_preload import preload_catalog
from optimizemycosts.pricing.catalog_batch import estimate_catalog_batch
from optimizemycosts.pricing.model_audit import audit_usage_models, compare_audit_files
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError
from optimizemycosts.pricing.usage import (
    ManualCatalogScenario, ManualCatalogScenarios, ManualCatalogSelector, estimate_catalog_scenario,
    estimate_catalog_scenarios, estimate_catalog_selector, estimate_usage, load_usage,
)
from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.scanner.static_cost import estimate_root_module
from optimizemycosts.scanner.offer_inventory import add_coverage_review_groups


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
                "attributes": {"regionCode": REGION, "group": "Reader", "usagetype": "EUC1-Request"},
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
                    "term": {"effectiveDate": "2026-01-01T00:00:00Z", "priceDimensions": {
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


def test_catalog_estimate_explicit_tier_offset_and_offline(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    args = ["catalog", "estimate", "AmazonQuickSight", "--region", REGION, "--sku", "SKU1",
            "--unit", "Requests", "--quantity", "40", "--tier-start", "90"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["status"] == "manual-scenario"
    assert data["component_usd_rounded"] == 0.25
    assert [tier["quantity"] for tier in data["tiers"]] == ["10", "30"]
    assert data["tier_start"] == "90"
    assert "not verified" in data["warnings"][0]
    assert len(calls) == 3

    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline scenario must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", unexpected_network)
    offline = CliRunner().invoke(app, [*args, "--offline"])
    assert offline.exit_code == 0, offline.output
    assert json.loads(offline.stdout)["component_usd"] == data["component_usd"]


def test_multiple_catalog_components_sum_before_rounding_and_report_publication_dates():
    offer = _offer("AmazonQuickSight")

    class FixtureCatalog:
        def prices(self, service, region, **kwargs):
            return {
                "products": [{"product": offer["products"]["SKU1"],
                              "terms": {"OnDemand": offer["terms"]["OnDemand"]["SKU1"]}}],
                "next_offset": None,
                "publication_date": "2026-01-02" if service == "First" else "2026-01-03",
                "warnings": [f"{service} warning"],
            }

    components = ManualCatalogScenarios((
        ManualCatalogScenario("First", "SKU1", "Requests", Decimal("0.4"), Decimal("0")),
        ManualCatalogScenario("Second", "SKU1", "Requests", Decimal("0.4"), Decimal("0")),
    ))
    result = estimate_catalog_scenarios(FixtureCatalog(), REGION, components)
    assert result["component_usd"] == "0.00800000000"
    assert result["component_usd_rounded"] == 0.01
    assert [component["component_usd_rounded"] for component in result["components"]] == [0.0, 0.0]
    assert result["catalog_publication_date"] is None
    assert "First warning" in result["warnings"]
    assert "Second warning" in result["warnings"]
    assert any("different catalog publication dates" in warning for warning in result["warnings"])

    invalid = ManualCatalogScenarios((components.components[0],
        ManualCatalogScenario("Second", "SKU1", "GB", Decimal(1), Decimal(0))))
    with pytest.raises(ValueError, match="component 2: Unsupported"):
        estimate_catalog_scenarios(FixtureCatalog(), REGION, invalid)


def test_batch_scenarios_find_skus_across_services_and_regions_without_guessing():
    class Catalog:
        def regions(self, service):
            return {"regions": {REGION: {}, "us-east-1": {}, "us-west-2": {}}}

        def prices(self, service, region, *, sku=None, **kwargs):
            if region == "us-west-2":
                raise OfferCatalogError("missing shard")
            offer = _offer(service)
            product = offer["products"]["SKU1"]
            product["sku"] = f"{service}{'A' if region == REGION else 'B'}"
            product["attributes"]["regionCode"] = region
            product["attributes"]["usagetype"] = "EUC1-Request"
            entries = [{"product": product, "terms": {"OnDemand": offer["terms"]["OnDemand"]["SKU1"]}}]
            if sku is None and region == "us-east-1":
                entries.append(entries[0])
            return {"products": entries, "next_offset": None,
                    "publication_date": offer["publicationDate"], "warnings": []}

    scenarios = {"schema_version": 1, "scenarios": [
        {"id": service, "offer_code": service, "regions": "all",
         "product_family": "Business Analytics", "attributes": {"group": "Reader"},
         "usage_type_suffix": "Request", "unit": "Requests",
         "quantity": 40, "tier_start": 90, "period": "month"}
        for service in ("AmazonQuickSight", "OtherService")
    ]}
    result = estimate_catalog_batch(Catalog(), scenarios)
    assert result["counts"] == {"estimated": 2, "unresolved": 4}
    for service in ("AmazonQuickSight", "OtherService"):
        rows = [r for r in result["results"] if r["id"] == service]
        assert [r["region"] for r in rows] == [REGION, "us-east-1", "us-west-2"]
        assert rows[0]["status"] == "manual-scenario"
        assert rows[0]["scenario"]["component_usd_rounded"] == 0.25
        assert rows[0]["scenario"]["sku"] == f"{service}A"
        assert rows[1]["status"] == "unresolved"
        assert "exactly one" in rows[1]["reason"]
        assert rows[2]["status"] == "unresolved"
        assert "missing shard" in rows[2]["reason"]
    assert result["requires_review"]


@pytest.mark.parametrize("invalid", [
    {"quantity": -1},
    {"tier_start": None},
    {"period": "hour"},
    {"regions": []},
    {"attributes": {}},
    {"usage_type_suffix": ""},
])
def test_batch_scenario_validates_all_inputs_before_accessing_catalog(invalid):
    class Catalog:
        def regions(self, service):
            raise AssertionError("Invalid input must not access the catalog")

    scenario = {"id": "test", "offer_code": "AmazonQuickSight", "regions": "all",
                "product_family": None, "attributes": {"group": "Reader"},
                "usage_type_suffix": "Request", "unit": "Requests",
                "quantity": 40, "tier_start": 90, "period": "month", **invalid}
    with pytest.raises(ValueError):
        estimate_catalog_batch(Catalog(), {"schema_version": 1, "scenarios": [scenario]})


def test_batch_cli_uses_cached_catalog_and_reports_missing_locations(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    OfferCatalog(cache_dir=tmp_path).prices("AmazonQuickSight", REGION)

    def unexpected_network(*args, **kwargs):
        raise AssertionError("Batch estimates are offline unless --fetch is supplied")

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", unexpected_network)
    scenario = {"id": "reader", "offer_code": "AmazonQuickSight", "regions": "all",
                "product_family": "Business Analytics", "attributes": {"group": "Reader"},
                "usage_type_suffix": "Request", "unit": "Requests",
                "quantity": 40, "tier_start": 90, "period": "month"}
    path = tmp_path / "batch.json"
    path.write_text(json.dumps({"schema_version": 1, "scenarios": [scenario]}))
    runner = CliRunner()
    result = runner.invoke(app, ["catalog", "batch-estimate", str(path)])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["counts"] == {"estimated": 1, "unresolved": 0}
    assert data["results"][0]["scenario"]["component_usd_rounded"] == 0.25
    scenario["regions"] = [REGION, "us-east-1"]
    path.write_text(json.dumps({"schema_version": 1, "scenarios": [scenario]}))
    result = runner.invoke(app, ["catalog", "batch-estimate", str(path)])
    assert result.exit_code == 2
    data = json.loads(result.stdout)
    assert data["counts"] == {"estimated": 1, "unresolved": 1}
    assert data["results"][1]["status"] == "unresolved"
    assert len(calls) == 3


@pytest.mark.parametrize(("second_usage", "status"), [
    ("EUC1-DifferentUsage", "manual-scenario"),
    ("EUC1-Request", "unresolved"),
])
def test_batch_filters_usage_type_before_checking_for_ambiguity(tmp_path, second_usage, status):
    catalog = OfferCatalog(cache_dir=tmp_path, offline=True)
    catalog.root.mkdir(parents=True)
    (catalog.root / "services.json").write_text(json.dumps({
        "offers": {"AmazonQuickSight": {"offerCode": "AmazonQuickSight"}},
    }))
    (catalog.root / "regions").mkdir()
    (catalog.root / "regions" / "AmazonQuickSight.json").write_text(json.dumps(_indexes("AmazonQuickSight")))
    offer = _offer("AmazonQuickSight")
    offer["products"]["SKU2"]["attributes"]["group"] = "Reader"
    offer["products"]["SKU2"]["attributes"]["usagetype"] = second_usage
    raw = tmp_path / "offer.json"
    raw.write_text(json.dumps(offer))
    database = catalog.root / "offers" / "AmazonQuickSight" / f"{REGION}.sqlite3"
    database.parent.mkdir(parents=True)
    OfferCatalog._build_database(raw, database, "AmazonQuickSight", REGION)
    scenario = {"id": "reader", "offer_code": "AmazonQuickSight", "regions": [REGION],
                "product_family": "Business Analytics", "attributes": {"group": "Reader"},
                "usage_type_suffix": "Request", "unit": "Requests",
                "quantity": 40, "tier_start": 90, "period": "month"}
    result = estimate_catalog_batch(catalog, {"schema_version": 1, "scenarios": [scenario]})
    assert result["results"][0]["status"] == status
    if status == "manual-scenario":
        assert result["results"][0]["scenario"]["sku"] == "SKU1"


def test_batch_scenario_rechecks_selected_product_after_catalog_change():
    class Catalog:
        def prices(self, service, region, *, sku=None, **kwargs):
            offer = _offer(service)
            product = offer["products"]["SKU1"]
            if sku is not None:
                product["attributes"]["group"] = "Author"
            return {"products": [{"product": product, "terms": {"OnDemand": offer["terms"]["OnDemand"]["SKU1"]}}],
                    "next_offset": None, "publication_date": offer["publicationDate"], "warnings": []}

    scenario = {"id": "reader", "offer_code": "AmazonQuickSight", "regions": [REGION],
                "product_family": "Business Analytics", "attributes": {"group": "Reader"},
                "usage_type_suffix": "Request", "unit": "Requests",
                "quantity": 40, "tier_start": 90, "period": "month"}
    result = estimate_catalog_batch(Catalog(), {"schema_version": 1, "scenarios": [scenario]})
    assert result["counts"]["unresolved"] == 1
    assert "does not match" in result["results"][0]["reason"]


def test_full_region_usage_type_filter_and_revalidation(tmp_path):
    catalog = OfferCatalog(cache_dir=tmp_path, offline=True)
    catalog.root.mkdir(parents=True)
    (catalog.root / "services.json").write_text(json.dumps({
        "offers": {"AmazonQuickSight": {"offerCode": "AmazonQuickSight"}},
    }))
    (catalog.root / "regions").mkdir()
    (catalog.root / "regions" / "AmazonQuickSight.json").write_text(json.dumps(_indexes("AmazonQuickSight")))
    offer = _offer("AmazonQuickSight")
    offer["products"]["SKU1"]["attributes"]["usagetype"] = f"{REGION}-Request"
    offer["products"]["SKU2"]["attributes"].update({
        "group": "Reader", "usagetype": "us-east-1-Request",
    })
    raw = tmp_path / "offer.json"
    raw.write_text(json.dumps(offer))
    database = catalog.root / "offers" / "AmazonQuickSight" / f"{REGION}.sqlite3"
    database.parent.mkdir(parents=True)
    OfferCatalog._build_database(raw, database, "AmazonQuickSight", REGION)
    products = catalog.prices("AmazonQuickSight", REGION, usage_suffix="Request")["products"]
    assert [entry["product"]["sku"] for entry in products] == ["SKU1"]

    selector = ManualCatalogSelector("AmazonQuickSight", "Business Analytics", {"group": "Reader"},
                                     "Request", "Requests", Decimal(40), Decimal(90))
    assert estimate_catalog_selector(catalog, REGION, selector)["component_usd_rounded"] == 0.25

    class ChangedCatalog:
        def prices(self, service, region, *, sku=None, **kwargs):
            entry = copy.deepcopy(products[0])
            if sku is not None:
                entry["product"]["attributes"]["usagetype"] = "us-east-1-Request"
            return {"products": [entry], "next_offset": None,
                    "publication_date": offer["publicationDate"], "warnings": []}

    with pytest.raises(ValueError, match="does not match"):
        estimate_catalog_selector(ChangedCatalog(), REGION, selector)


@pytest.mark.parametrize("multiple", [False, True])
def test_static_estimate_selects_catalog_skus_for_any_resource_and_its_region(
    monkeypatch, tmp_path, multiple
):
    calls = []
    _mock_aws(monkeypatch, calls)
    OfferCatalog(cache_dir=tmp_path).prices("AmazonQuickSight", REGION)
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tf").write_text(
        'resource "aws_quicksight_analysis" "example" { region = "eu-central-1" }\n'
    )
    selector = {"offer_code": "AmazonQuickSight", "product_family": "Business Analytics",
                "attributes": {"group": "Reader"}, "usage_type_suffix": "Request",
                "unit": "Requests", "quantity": 40, "tier_start": 90, "period": "month"}
    entry = {"catalog_selectors": [selector, selector]} if multiple else {"catalog_selector": selector}
    usage_file = tmp_path / "usage.json"
    usage_file.write_text(json.dumps({"aws_quicksight_analysis.example": entry}))
    usage = load_usage(usage_file)
    pricing = PublicCatalogPricing(region="us-east-1", cache_dir=tmp_path, offline=True)
    catalog = OfferCatalog(cache_dir=tmp_path, offline=True)
    result = estimate_root_module(source, pricing, usage=usage, usage_catalog=catalog)
    resource = result["resources"][0]
    assert resource["status"] == "manual-scenario"
    assert resource["region"] == REGION
    assert resource["monthly_usd"] == (0.50 if multiple else 0.25)
    assert "not verified" in resource["reason"]


def test_static_selector_does_not_fall_back_to_an_unmatched_product(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    OfferCatalog(cache_dir=tmp_path).prices("AmazonQuickSight", REGION)
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tf").write_text('resource "aws_quicksight_analysis" "example" {}\n')
    selector = {"offer_code": "AmazonQuickSight", "product_family": "Business Analytics",
                "attributes": {"group": "NotPresent"}, "usage_type_suffix": "Request",
                "unit": "Requests", "quantity": 40, "tier_start": 90, "period": "month"}
    usage_file = tmp_path / "usage.json"
    usage_file.write_text(json.dumps({"aws_quicksight_analysis.example": {"catalog_selector": selector}}))
    pricing = PublicCatalogPricing(region=REGION, cache_dir=tmp_path, offline=True)
    with pytest.raises(ValueError, match="Expected exactly one"):
        estimate_root_module(source, pricing, usage=load_usage(usage_file),
                             usage_catalog=OfferCatalog(cache_dir=tmp_path, offline=True))


def test_usage_scenario_matches_one_terragrunt_resource_instance(monkeypatch, tmp_path):
    _mock_aws(monkeypatch, [])
    OfferCatalog(cache_dir=tmp_path).prices("AmazonQuickSight", REGION)
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text("""
        resource "aws_quicksight_analysis" "example" {
          for_each = { first = 1, second = 2 }
          region = "eu-central-1"
        }
    """)
    live = tmp_path / "live"
    unit = live / "app"
    unit.mkdir(parents=True)
    (unit / "terragrunt.hcl").write_text('terraform { source = "../../module" }')
    selector = {"offer_code": "AmazonQuickSight", "product_family": "Business Analytics",
                "attributes": {"group": "Reader"}, "usage_type_suffix": "Request",
                "unit": "Requests", "quantity": 40, "tier_start": 90, "period": "month"}
    usage_file = tmp_path / "usage.json"
    usage_file.write_text(json.dumps({
        'app::aws_quicksight_analysis.example["first"]': {"catalog_selector": selector}
    }))
    pricing = PublicCatalogPricing(region=REGION, cache_dir=tmp_path, offline=True)
    result = estimate_root_module(
        live, pricing, usage=load_usage(usage_file),
        usage_catalog=OfferCatalog(cache_dir=tmp_path, offline=True),
    )
    rows = {row["address"]: row for row in result["resources"]}
    assert rows['app::aws_quicksight_analysis.example["first"]']["monthly_usd"] == 0.25
    assert rows['app::aws_quicksight_analysis.example["second"]']["monthly_usd"] is None


def test_model_audit_reports_compatible_incompatible_and_unavailable_offline(monkeypatch, tmp_path):
    class FixtureCatalog(OfferCatalog):
        def __init__(self):
            super().__init__(cache_dir=tmp_path, offline=True)

        def regions(self, service, *, refresh=False):
            assert service == "AmazonS3"
            return {"regions": {REGION: {}, "us-east-1": {}, "us-west-2": {}}}

        def prices(self, service, region, **kwargs):
            assert service == "AmazonS3"
            if region == "us-west-2":
                raise OfferCatalogError("missing cached offer")
            offer = _offer(service)
            product = offer["products"]["SKU1"]
            product["productFamily"] = "Storage"
            product["attributes"] = {
                "regionCode": REGION, "storageClass": "General Purpose", "volumeType": "Standard",
                "operation": "", "usagetype": "EUC1-TimedStorage-ByteHrs",
            }
            terms = offer["terms"]["OnDemand"]["SKU1"]
            for dimension in terms["term"]["priceDimensions"].values():
                dimension["unit"] = "GB-Mo"
            return {"products": [{"product": product, "terms": {"OnDemand": terms}}],
                    "next_offset": None, "publication_date": offer["publicationDate"], "warnings": []}

    fixture = FixtureCatalog()
    monkeypatch.setattr("optimizemycosts.cli.OfferCatalog", lambda *, offline: fixture if offline else None)
    result = CliRunner().invoke(app, ["catalog", "audit-models", "--resource", "aws_s3_bucket", "--all-regions"])
    assert result.exit_code == 2, result.output
    data = json.loads(result.stdout)
    assert data["scope"] == "catalog-compatibility-only" and data["offline"] is True
    assert data["counts"] == {"compatible": 1, "incompatible": 1, "unavailable": 1}
    rows = {row["region"]: row for row in data["results"]}
    assert rows[REGION]["sku"] == "SKU1"
    assert rows[REGION]["product_family"] == "Storage"
    assert rows[REGION]["matched_attributes"]["storageClass"] == "General Purpose"
    assert rows[REGION]["usage_type"] == "EUC1-TimedStorage-ByteHrs"
    assert rows[REGION]["rule"]["usage_suffix"] == "TimedStorage-ByteHrs"
    assert len(rows[REGION]["rule_fingerprint"]) == 64
    assert rows[REGION]["tiers"][1]["unit_price_usd"] == "0.0050000000"
    assert rows["us-east-1"]["status"] == "incompatible"
    assert "region or attributes" in rows["us-east-1"]["reason"]
    assert rows["us-west-2"]["reason"] == "missing cached offer"
    assert "does not verify Terraform" in data["warnings"][0]
    assert not any("monthly_usd" in row for row in data["results"])

    success = CliRunner().invoke(app, ["catalog", "audit-models", "--resource", "aws_s3_bucket", "--region", REGION])
    assert success.exit_code == 0, success.output
    assert json.loads(success.stdout)["counts"] == {"compatible": 1, "incompatible": 0, "unavailable": 0}
    fixture.warnings.append("Using stale cached offer.")
    stale = CliRunner().invoke(app, ["catalog", "audit-models", "--resource", "aws_s3_bucket", "--region", REGION])
    assert stale.exit_code == 2
    assert json.loads(stale.stdout)["catalog_warnings"] == ["Using stale cached offer."]
    unknown = CliRunner().invoke(app, ["catalog", "audit-models", "--resource", "aws_unmodeled", "--region", REGION])
    assert unknown.exit_code == 2 and "Unknown" in unknown.output
    with pytest.raises(ValueError, match="requires an offline catalog"):
        audit_usage_models(OfferCatalog(cache_dir=tmp_path), ["aws_s3_bucket"], [REGION])


@pytest.mark.parametrize(("unfiltered_products", "reason_code"), [
    ([], "usage_type_no_match"),
    ([{"product": {"sku": "other"}}], "product_filters_no_match"),
])
def test_model_audit_distinguishes_absent_usage_type_from_filter_mismatch(
    tmp_path, unfiltered_products, reason_code,
):
    class FixtureCatalog(OfferCatalog):
        def prices(self, service, region, **kwargs):
            products = [] if kwargs.get("attributes") else unfiltered_products
            return {"products": products, "next_offset": None,
                    "publication_date": "2026-01-02", "warnings": []}

    report = audit_usage_models(
        FixtureCatalog(cache_dir=tmp_path, offline=True), ["aws_s3_bucket"], [REGION]
    )
    assert report["counts"]["incompatible"] == 1
    assert report["results"][0]["reason_code"] == reason_code


def _audit_snapshot():
    return {
        "schema_version": 1, "scope": "catalog-compatibility-only", "offline": True,
        "counts": {"compatible": 1, "incompatible": 0, "unavailable": 0},
        "catalog_warnings": [],
        "results": [{
            "resource_type": "aws_s3_bucket", "usage_field": "standard_storage_gb_month",
            "architecture": None, "offer_code": "AmazonS3", "region": REGION,
            "rule_fingerprint": "a" * 64, "status": "compatible", "sku": "SKU1", "unit": "GB-Mo",
            "effective_date": "2026-01-01", "catalog_publication_date": "2026-01-02",
            "tiers": [{"begin": "0", "end": "100", "unit_price_usd": "0.0100", "quantity": "0"},
                      {"begin": "100", "end": "Inf", "unit_price_usd": "0.005", "quantity": "0"}],
        }],
    }


def test_compare_model_audits_detects_prices_skus_and_rule_changes(tmp_path):
    baseline = _audit_snapshot()
    current = copy.deepcopy(baseline)
    row = current["results"][0]
    row["sku"] = "SKU2"
    row["rule_fingerprint"] = "b" * 64
    row["tiers"][1]["unit_price_usd"] = "0.006"
    before_path, after_path = tmp_path / "before.json", tmp_path / "after.json"
    before_path.write_text(json.dumps(baseline))
    after_path.write_text(json.dumps(current))
    result = CliRunner().invoke(app, ["catalog", "compare-model-audits", str(before_path), str(after_path)])
    assert result.exit_code == 2, result.output
    report = json.loads(result.stdout)
    assert report["requires_review"] is True
    assert report["counts"]["changed"] == 1
    assert set(report["changes"][0]["fields"]) == {"rule_fingerprint", "sku", "price_tiers"}
    assert report["changes"][0]["after"]["tiers"][1]["unit_price_usd"] == "0.006"
    assert "recommendation" in report["warnings"][0]


def test_compare_model_audits_ignores_decimal_format_but_reports_publication(tmp_path):
    baseline = _audit_snapshot()
    current = copy.deepcopy(baseline)
    current["results"][0]["tiers"][0]["unit_price_usd"] = "0.01"
    current["results"][0]["catalog_publication_date"] = "2026-01-03"
    before_path, after_path = tmp_path / "before.json", tmp_path / "after.json"
    before_path.write_text(json.dumps(baseline))
    after_path.write_text(json.dumps(current))
    result = CliRunner().invoke(app, ["catalog", "compare-model-audits", str(before_path), str(after_path)])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["requires_review"] is False
    assert report["counts"]["unchanged"] == 1 and report["counts"]["metadata_updated"] == 1
    assert report["metadata_updates"][0]["after"] == "2026-01-03"


def test_compare_model_audits_detects_usage_type_drift(tmp_path):
    baseline = _audit_snapshot()
    baseline["results"][0]["usage_type"] = "EUC1-TimedStorage-ByteHrs"
    current = copy.deepcopy(baseline)
    current["results"][0]["usage_type"] = "EUC1-NewStorageType"
    before_path, after_path = tmp_path / "before.json", tmp_path / "after.json"
    before_path.write_text(json.dumps(baseline))
    after_path.write_text(json.dumps(current))
    report = compare_audit_files(before_path, after_path)
    assert report["requires_review"]
    assert report["changes"][0]["fields"] == ["usage_type"]


def test_compare_model_audits_flags_unresolved_added_removed_and_stale(tmp_path):
    baseline = _audit_snapshot()
    current = copy.deepcopy(baseline)
    current["results"][0]["status"] = "incompatible"
    current["results"][0]["reason"] = "No matching product."
    current["counts"] = {"compatible": 0, "incompatible": 1, "unavailable": 0}
    extra = copy.deepcopy(current["results"][0])
    extra.update(region="us-west-2", status="unavailable", reason="No cache.")
    current["results"].append(extra)
    current["counts"]["unavailable"] = 1
    current["catalog_warnings"] = ["Stale cache."]
    removed = copy.deepcopy(baseline["results"][0])
    removed["region"] = "us-east-1"
    baseline["results"].append(removed)
    baseline["counts"]["compatible"] = 2
    before_path, after_path = tmp_path / "before.json", tmp_path / "after.json"
    before_path.write_text(json.dumps(baseline))
    after_path.write_text(json.dumps(current))
    report = compare_audit_files(before_path, after_path)
    assert report["requires_review"] is True
    assert {key: report["counts"][key] for key in ("changed", "added", "removed", "unresolved")} == {
        "changed": 1, "added": 1, "removed": 1, "unresolved": 2,
    }
    assert report["catalog_warnings"]["current"] == ["Stale cache."]


@pytest.mark.parametrize("problem", ["duplicate", "count", "bool-count", "gap", "nan", "missing-rule", "version"])
def test_compare_model_audits_rejects_malformed_snapshots(tmp_path, problem):
    baseline = _audit_snapshot()
    if problem == "duplicate":
        baseline["results"].append(copy.deepcopy(baseline["results"][0]))
        baseline["counts"]["compatible"] = 2
    elif problem == "count":
        baseline["counts"]["compatible"] = 0
    elif problem == "bool-count":
        baseline["counts"]["compatible"] = True
    elif problem == "gap":
        baseline["results"][0]["tiers"][1]["begin"] = "101"
    elif problem == "nan":
        baseline["results"][0]["tiers"][0]["unit_price_usd"] = "NaN"
    elif problem == "missing-rule":
        del baseline["results"][0]["rule_fingerprint"]
    else:
        baseline["schema_version"] = 2
    before_path, after_path = tmp_path / "before.json", tmp_path / "after.json"
    before_path.write_text(json.dumps(baseline))
    after_path.write_text(json.dumps(_audit_snapshot()))
    result = CliRunner().invoke(app, ["catalog", "compare-model-audits", str(before_path), str(after_path)])
    assert result.exit_code == 2
    assert not result.stdout.lstrip().startswith("{")


def test_provider_schema_candidates_remain_unverified_and_offline(monkeypatch, tmp_path):
    calls = []
    _mock_aws(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    OfferCatalog(cache_dir=tmp_path).services()
    schema = tmp_path / "schema.json"
    schema.write_text(json.dumps({
        "format_version": "1.0",
        "provider_schemas": {"registry.terraform.io/hashicorp/aws": {
            "resource_schemas": {name: {"block": {}} for name in (
                "aws_opensearch_domain", "aws_s3_bucket", "aws_quicksight_analysis", "aws_something_else"
            )},
            "data_source_schemas": {"aws_s3_bucket": {"block": {}}},
        }},
    }))

    def unexpected_network(*args, **kwargs):
        raise AssertionError("schema discovery must be offline")

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", unexpected_network)
    result = CliRunner().invoke(app, ["catalog", "schema-candidates", str(schema)])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["counts"] == {"modeled": 1, "related": 1, "name-candidate": 1, "unresolved": 1}
    rows = {row["resource_type"]: row for row in data["resources"]}
    assert rows["aws_quicksight_analysis"]["offer_candidates"] == ["AmazonQuickSight"]
    assert rows["aws_quicksight_analysis"]["mapping"] == "name-candidate"
    assert rows["aws_something_else"]["offer_candidates"] == []
    assert rows["aws_quicksight_analysis"]["cost_classification"] == "unknown"
    assert rows["aws_quicksight_analysis"]["model_status"] == "unsupported"
    groups = {(group["kind"], group["offer_candidate"]): group for group in data["review_groups"]}
    assert groups[("offer_candidate", "AmazonQuickSight")]["resource_types"] == ["aws_quicksight_analysis"]
    assert groups[("offer_candidate", "AmazonQuickSight")]["classification_counts"] == {"unknown": 1}
    assert groups[("offer_candidate", "AmazonS3")]["classification_counts"] == {"usage_charge_possible": 1}
    assert groups[("no_candidate", None)]["resource_types"] == ["aws_something_else"]
    assert groups[("no_candidate", None)]["resource_family"] == "something"
    assert "not validated" in data["warnings"][0]
    assert len(calls) == 1

    schema.write_text('{"format_version":"2.0","provider_schemas":{}}')
    invalid = CliRunner().invoke(app, ["catalog", "schema-candidates", str(schema)])
    assert invalid.exit_code == 2
    assert "supported 1.x" in invalid.output
    schema.write_text('{"format_version":"1.0","format_version":"1.0","provider_schemas":{}}')
    duplicate = CliRunner().invoke(app, ["catalog", "schema-candidates", str(schema)])
    assert duplicate.exit_code == 2
    assert "Duplicate schema key" in duplicate.output


def test_schema_review_groups_keep_ambiguous_offers_separate():
    inventory = {"resources": [
        {"resource_type": "aws_example_a", "offer_candidates": ["AmazonExample"]},
        {"resource_type": "aws_example_b", "offer_candidates": ["AmazonExample", "AWSExample"]},
        {"resource_type": "aws_example_c", "offer_candidates": []},
        {"resource_type": "aws_other_c", "offer_candidates": []},
    ], "warnings": []}
    coverage = {"resources": [
        {"resource_type": name, "cost_classification": "unknown", "status": "unsupported"}
        for name in ("aws_example_a", "aws_example_b", "aws_example_c", "aws_other_c")
    ]}
    add_coverage_review_groups(inventory, coverage)
    groups = {(group["kind"], group["offer_candidate"]): group for group in inventory["review_groups"]}
    assert groups[("offer_candidate", "AmazonExample")]["resource_types"] == ["aws_example_a"]
    assert groups[("ambiguous", None)]["resource_types"] == ["aws_example_b"]
    unmatched = {group["resource_family"]: group for group in inventory["review_groups"]
                 if group["kind"] == "no_candidate"}
    assert unmatched["example"]["resource_types"] == ["aws_example_c"]
    assert unmatched["other"]["resource_types"] == ["aws_other_c"]
    assert all(row["cost_classification"] == "unknown" for row in inventory["resources"])
    coverage["resources"].pop()
    with pytest.raises(OfferCatalogError, match="schema changed"):
        add_coverage_review_groups(inventory, coverage)


def test_resource_coverage_reports_each_schema_resource_without_claiming_validation(monkeypatch, tmp_path):
    schema = tmp_path / "schema.json"
    names = (
        "aws_instance", "aws_eip", "aws_eks_cluster", "aws_s3_bucket",
        "aws_cloudwatch_log_group", "aws_ecs_task_definition", "aws_iam_role",
        "aws_elasticache_cluster", "aws_unknown_service", "aws_vpc", "aws_nat_gateway",
        "aws_iam_policy", "aws_flow_log",
    )
    schema.write_text(json.dumps({
        "format_version": "1.0", "provider_schemas": {
            "registry.terraform.io/hashicorp/aws": {
                "resource_schemas": {name: {"block": {}} for name in names},
            },
        },
    }))

    def unexpected_network(*args, **kwargs):
        raise AssertionError("resource coverage must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.httpx.stream", unexpected_network)
    runner = CliRunner()
    result = runner.invoke(app, ["catalog", "resource-coverage", str(schema), "--provider-version", "6.73.0"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["provider_version"] == "6.73.0"
    assert data["counts"] == {
        "verified": 0, "partial_model": 4, "catalog_model_unverified": 2,
        "no_direct_charge_unverified": 4, "unsupported": 3,
    }
    rows = {row["resource_type"]: row for row in data["resources"]}
    assert list(rows) == sorted(names)
    assert rows["aws_instance"]["static_estimate"] == rows["aws_instance"]["plan_review"] == "partial"
    assert rows["aws_eip"]["static_estimate"] == "unknown"
    assert rows["aws_eip"]["plan_review"] == "partial"
    assert rows["aws_eks_cluster"]["static_estimate"] == "scenario"
    assert rows["aws_s3_bucket"]["static_estimate"] == "usage-scenario"
    assert rows["aws_cloudwatch_log_group"]["plan_review"] == "usage-unknown"
    assert rows["aws_ecs_task_definition"]["plan_review"] == "no-direct-charge"
    assert rows["aws_ecs_task_definition"]["built_in_spec"] == "disabled"
    assert rows["aws_elasticache_cluster"]["built_in_spec"] == "disabled"
    assert rows["aws_unknown_service"]["status"] == "unsupported"
    assert rows["aws_instance"]["cost_classification"] == "direct_charge_possible"
    assert rows["aws_ecs_task_definition"]["cost_classification"] == "indirect_charge_possible"
    assert rows["aws_eip"]["cost_classification"] == "conditional_charge_possible"
    assert rows["aws_cloudwatch_log_group"]["cost_classification"] == "usage_charge_possible"
    assert rows["aws_vpc"]["cost_classification"] == "no_direct_charge"
    assert rows["aws_vpc"]["price_components"][0]["name"] == "vpc_itself"
    assert "not been established" in rows["aws_unknown_service"]["classification_reason"]
    assert rows["aws_nat_gateway"]["price_components"][0]["unit"] == "Hrs"
    assert "availability_mode" in rows["aws_nat_gateway"]["price_components"][0]["inputs"]
    assert rows["aws_iam_role"]["cost_classification"] == "no_direct_charge"
    assert rows["aws_iam_policy"]["cost_classification"] == "unknown"
    assert rows["aws_flow_log"]["cost_classification"] == "usage_charge_possible"
    assert rows["aws_flow_log"]["plan_review"] == "usage-unknown"
    assert rows["aws_flow_log"]["classification_evidence"][0]["source"].startswith("https://docs.aws.amazon.com/")
    assert "v6.73.0" in rows["aws_flow_log"]["classification_evidence"][1]["source"]
    assert rows["aws_unknown_service"]["classification_evidence"] == []
    assert rows["aws_instance"]["model_evidence"] == "service_pricing_reviewed"
    assert rows["aws_unknown_service"]["model_evidence"] == "unassessed"
    assert all(row["status"] != "verified" for row in rows.values())
    assert all(
        row["classification_evidence"][0]["source"].startswith(
            ("https://aws.amazon.com/", "https://docs.aws.amazon.com/")
        )
        for row in rows.values() if row["classification_evidence"]
    )
    assert sum(data["cost_classification_counts"].values()) == len(names)
    assert runner.invoke(app, ["catalog", "resource-coverage", str(schema), "--provider-version", "6.73.0"]).stdout == result.stdout

    schema.write_text('{"format_version":"1.0","provider_schemas":{}}')
    invalid = runner.invoke(app, ["catalog", "resource-coverage", str(schema)])
    assert invalid.exit_code == 2
    assert "resource_schemas" in invalid.output


def test_resource_coverage_classifies_reviewed_types_without_generalizing(tmp_path):
    expected = {
        "aws_iam_role": "no_direct_charge",
        "aws_iam_role_policy": "no_direct_charge",
        "aws_iam_role_policy_attachment": "no_direct_charge",
        "aws_flow_log": "usage_charge_possible",
        "aws_ecs_cluster": "indirect_charge_possible",
        "aws_db_instance": "direct_charge_possible",
        "aws_eks_cluster": "direct_charge_possible",
        "aws_s3_bucket": "usage_charge_possible",
        "aws_lambda_function": "usage_charge_possible",
        "aws_lb": "direct_charge_possible",
        "aws_dynamodb_table": "conditional_charge_possible",
        "aws_opensearch_domain": "direct_charge_possible",
        "aws_redshift_cluster": "direct_charge_possible",
        "aws_elasticache_cluster": "direct_charge_possible",
        "aws_route53_zone": "conditional_charge_possible",
        "aws_sqs_queue": "usage_charge_possible",
        "aws_sns_topic": "usage_charge_possible",
        "aws_athena_workgroup": "usage_charge_possible",
        "aws_ecr_repository": "usage_charge_possible",
        "aws_apigatewayv2_api": "usage_charge_possible",
        "aws_kinesis_stream": "conditional_charge_possible",
        "aws_secretsmanager_secret": "conditional_charge_possible",
        "aws_kms_key": "conditional_charge_possible",
        "aws_iam_policy": "unknown",
        "aws_route53_record": "unknown",
    }
    schema = tmp_path / "schema.json"
    schema.write_text(json.dumps({
        "format_version": "1.0", "provider_schemas": {
            "registry.terraform.io/hashicorp/aws": {
                "resource_schemas": {name: {"block": {}} for name in expected},
            },
        },
    }))
    result = CliRunner().invoke(app, ["catalog", "resource-coverage", str(schema)])
    assert result.exit_code == 0, result.output
    rows = {row["resource_type"]: row for row in json.loads(result.stdout)["resources"]}
    assert {name: row["cost_classification"] for name, row in rows.items()} == expected
    for name in expected:
        if expected[name] != "unknown":
            assert len(rows[name]["classification_evidence"]) == 2
            assert rows[name]["classification_reason"]
            assert rows[name]["status"] != "verified"


@pytest.mark.parametrize("mismatch", ["region", "family", "attribute"])
def test_usage_rechecks_catalog_product_metadata_before_pricing(mismatch):
    offer = _offer("AmazonS3")
    product = offer["products"]["SKU1"]
    product["productFamily"] = "Storage"
    product["attributes"] = {
        "regionCode": REGION, "storageClass": "General Purpose", "volumeType": "Standard",
        "operation": "", "usagetype": "EUC1-TimedStorage-ByteHrs",
    }
    if mismatch == "region":
        product["attributes"]["regionCode"] = "us-east-1"
    elif mismatch == "family":
        product["productFamily"] = "Other"
    else:
        product["attributes"]["storageClass"] = "Other"
    terms = offer["terms"]["OnDemand"]["SKU1"]
    for dimension in terms["term"]["priceDimensions"].values():
        dimension["unit"] = "GB-Mo"

    class FixtureCatalog:
        def prices(self, *args, **kwargs):
            return {"products": [{"product": product, "terms": {"OnDemand": terms}}],
                    "next_offset": None, "publication_date": offer["publicationDate"], "warnings": []}

    with pytest.raises(ValueError, match="does not match the requested region or attributes"):
        estimate_usage(FixtureCatalog(), REGION, "aws_s3_bucket", {"standard_storage_gb_month": Decimal(100)})


@pytest.mark.parametrize(("extra", "message"), [
    (["--unit", "GB"], "Unsupported"),
    (["--sku", "missing"], "not found"),
    (["--quantity", "-1"], "quantity must be between"),
    (["--tier-start", "NaN"], "tier start must be between"),
    (["--quantity", "invalid"], "must be decimal numbers"),
])
def test_catalog_estimate_rejects_invalid_or_unmatched_inputs(monkeypatch, tmp_path, extra, message):
    calls = []
    _mock_aws(monkeypatch, calls)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    args = ["catalog", "estimate", "AmazonQuickSight", "--region", REGION, "--sku", "SKU1",
            "--unit", "Requests", "--quantity", "40", "--tier-start", "0", *extra]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2
    assert message in result.output
    assert not result.stdout.lstrip().startswith("{")


@pytest.mark.parametrize(("problem", "message"), [
    ("region", "region does not match"),
    ("multiple-terms", "exactly one On-Demand term"),
    ("term-attributes", "Unsupported On-Demand term"),
    ("dependencies", "Unsupported"),
    ("gap", "gaps or overlap"),
    ("mixed-unit", "Unsupported"),
])
def test_catalog_estimate_rejects_ambiguous_prices(problem, message):
    offer = _offer("AmazonQuickSight")
    product = offer["products"]["SKU1"]
    terms = offer["terms"]["OnDemand"]["SKU1"]
    dimensions = terms["term"]["priceDimensions"]
    if problem == "region":
        product["attributes"]["regionCode"] = "us-east-1"
    elif problem == "multiple-terms":
        terms["other"] = terms["term"]
    elif problem == "term-attributes":
        terms["term"]["termAttributes"] = {"condition": "unknown"}
    elif problem == "dependencies":
        dimensions["first"]["appliesTo"] = ["other-price"]
    elif problem == "gap":
        dimensions["second"]["beginRange"] = "101"
    elif problem == "mixed-unit":
        dimensions["second"]["unit"] = "GB"

    class FixtureCatalog:
        def prices(self, *args, **kwargs):
            return {"products": [{"product": product, "terms": {"OnDemand": terms}}],
                    "next_offset": None, "publication_date": offer["publicationDate"], "warnings": []}

    with pytest.raises(ValueError, match=message):
        estimate_catalog_scenario(
            FixtureCatalog(), "AmazonQuickSight", REGION, "SKU1", Decimal(150), "Requests", Decimal(0)
        )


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

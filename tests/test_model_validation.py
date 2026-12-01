"""The verified label must be earned by every gate and lost when any gate fails."""

import ast
import gzip
import json
import re
from importlib.resources import files
from pathlib import Path

import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.pricing.model_validation import (
    EXCLUDED_COMPONENTS,
    MODELS,
    REVIEWED_PROVIDER_VERSION,
    evaluate_model,
    load_price_evidence,
    price_evidence_mismatches,
)
from optimizemycosts.scanner.model_coverage import provider_version_from_lock_file, resource_model_coverage
from tests.test_network_storage_models import EvidencePricing

ROOT = Path(__file__).resolve().parents[1]
REGIONS = {"eu-central-1", "eu-west-1", "us-east-1", "us-west-2", "ap-southeast-1", "ap-northeast-1"}


def full_attributes(name):
    return set(MODELS[name].classified())


def test_registry_entries_are_complete_and_their_tests_exist():
    assert set(MODELS) == {"aws_nat_gateway", "aws_eip", "aws_ebs_volume", "aws_lb"}
    for name, spec in MODELS.items():
        assert spec.documents and all(
            d["source"].startswith("https://") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d["checked_at"]) and d["claim"]
            for d in spec.documents
        )
        assert any(c.kind == "priced" for c in spec.components)
        assert spec.limitations and spec.evidence_components and spec.tests
        # Attributes are classified once; a role overlap would hide a decision.
        roles = [spec.priced_attributes, spec.guard_attributes, spec.neutral_attributes]
        assert sum(len(role) for role in roles) == len(spec.classified())
        for reference in spec.tests:
            path, _, function = reference.partition("::")
            tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
            assert function in {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}, reference
        assert EXCLUDED_COMPONENTS[name] and all(
            c["kind"] in {"usage", "external", "unmodeled-configuration"} for c in EXCLUDED_COMPONENTS[name]
        )


def test_price_evidence_covers_every_bundled_region_with_unique_references():
    evidence = load_price_evidence()
    assert set(evidence["regions"]) == REGIONS == set(json.loads((ROOT / "data/aws-price-regions.json").read_text()))
    needed = {c for spec in MODELS.values() for c in spec.evidence_components}
    for region, offers in evidence["regions"].items():
        found = {name: entry for offer in offers for name, entry in offer["components"].items()}
        for name in needed:
            assert found[name]["unique"] and len(found[name]["candidates"]) == 1, (region, name)
            assert re.fullmatch(r"(?:[A-Z0-9]+-)?(?:NatGateway-Hours|EBS:VolumeUsage\.gp[23]|PublicIPv4:\w+|LoadBalancerUsage)",
                                found[name]["candidates"][0]["usage_type"]), (region, name)


def evaluate(name="aws_nat_gateway", attributes=None, version=REVIEWED_PROVIDER_VERSION, pricing="evidence"):
    return evaluate_model(
        name, full_attributes(name) if attributes is None else attributes, version,
        EvidencePricing(region="us-east-1", offline=True) if pricing == "evidence" else pricing,
    )


@pytest.mark.parametrize("name", sorted(MODELS))
def test_all_gates_pass_for_reviewed_inputs(name):
    result = evaluate(name)
    assert result["verified"] is True
    assert {gate: item["passed"] for gate, item in result["gates"].items()} == dict.fromkeys(
        ["documents", "attribute_review", "provider_version", "price_evidence"], True
    )
    assert result["excluded_components"] and result["limitations"]


@pytest.mark.parametrize("name", sorted(MODELS))
def test_new_provider_attribute_drops_verification_until_reviewed(name):
    result = evaluate(name, attributes=full_attributes(name) | {"brand_new_price_driver"})
    assert result["verified"] is False
    assert result["gates"]["attribute_review"]["unreviewed_attributes"] == ["brand_new_price_driver"]


def test_version_schema_and_catalog_gates_each_fail_independently():
    assert evaluate(version="6.99.0")["verified"] is False
    assert evaluate(version=None)["gates"]["provider_version"]["passed"] is False
    assert evaluate_model("aws_nat_gateway", None, REVIEWED_PROVIDER_VERSION, EvidencePricing(offline=True))[
        "gates"]["attribute_review"]["passed"] is False
    assert evaluate(pricing=None)["gates"]["price_evidence"]["passed"] is False
    assert evaluate_model("aws_instance", set(), REVIEWED_PROVIDER_VERSION, None) is None


class StalePricing(EvidencePricing):
    """A catalog whose NAT SKU or rate no longer matches the independent reference."""

    def nat_gateway_hourly_quote(self, region=None):
        quote = super().nat_gateway_hourly_quote(region)
        return quote.__class__(quote.amount, "USD", quote.unit, quote.effective_date, quote.description,
                               "SOME-REGIONAL-SKU", quote.source, quote.catalog_publication_date)

    def ebs_storage_quote(self, volume_type, region=None):
        quote = super().ebs_storage_quote(volume_type, region)
        return quote.__class__(quote.amount + 0.01, "USD", quote.unit, quote.effective_date, quote.description,
                               quote.sku, quote.source, quote.catalog_publication_date)

    def public_ipv4_hourly_quote(self, region=None):
        return None


@pytest.mark.parametrize(("name", "fragment"), [
    ("aws_nat_gateway", "SOME-REGIONAL-SKU"),
    ("aws_ebs_volume", "differs from reference"),
    ("aws_eip", "no unique price"),
])
def test_stale_or_wrong_catalog_selection_is_not_verified(name, fragment):
    result = evaluate(name, pricing=StalePricing(region="us-east-1", offline=True))
    assert result["verified"] is False
    problems = result["gates"]["price_evidence"]["problems"]
    assert problems and any(fragment in problem for problem in problems)


def test_bundled_catalog_selects_the_zonal_nat_sku_in_every_region():
    catalog = json.loads(gzip.decompress(files("optimizemycosts").joinpath(
        "data", "aws-price-catalog.json.gz").read_bytes()))
    rows = [row for row in catalog["prices"] if row["kind"] == "nat_gateway"]
    assert {row["attributes"]["regionCode"] for row in rows} == REGIONS
    assert all(re.fullmatch(r"(?:[A-Z0-9]+-)?NatGateway-Hours", row["attributes"]["usagetype"]) for row in rows)
    pricing = PublicCatalogPricing(offline=True)
    for region in REGIONS:
        quote = pricing.nat_gateway_hourly_quote(region)
        assert quote is not None and "Regional" not in quote.description


def _catalog(rows):
    return {"prices": rows, "source_publication_dates": {}}


def _row(kind, sku, amount, usage_type, region="us-east-1", **attributes):
    return {"kind": kind, "sku": sku, "unit": "Hrs", "amount": amount, "currency": "USD",
            "effective_date": "2026-11-01T00:00:00Z", "description": sku,
            "attributes": {"regionCode": region, "usagetype": usage_type, **attributes}}


def test_catalog_selector_ignores_regional_nat_and_requires_both_ipv4_rates():
    pricing = PublicCatalogPricing(offline=True)
    nat_filters = [{"Field": "regionCode", "Value": "us-east-1"}, {"Field": "productFamily", "Value": "NAT Gateway"}]
    rows = [
        _row("nat_gateway", "REGIONAL", 0.05, "RegionalNatGateway-Hours"),
        _row("nat_gateway", "ZONAL", 0.045, "NatGateway-Hours"),
        _row("nat_gateway", "LEGACY", 0.045, ""),
    ]
    quote = pricing._find_catalog_price(_catalog(rows), "AmazonEC2", nat_filters, units=("Hrs",))
    assert quote is not None and quote.sku == "ZONAL" and quote.amount == 0.045
    only_regional = _catalog([rows[0]])
    assert pricing._find_catalog_price(only_regional, "AmazonEC2", nat_filters, units=("Hrs",)) is None

    ip_filters = [{"Field": "regionCode", "Value": "us-east-1"}, {"Field": "group", "Value": "VPCPublicIPv4Address"}]
    group = {"group": "VPCPublicIPv4Address"}
    in_use = _row("public_ipv4", "INUSE", 0.005, "PublicIPv4:InUseAddress", **group)
    idle = _row("public_ipv4", "IDLE", 0.005, "PublicIPv4:IdleAddress", **group)
    for order in ([idle, in_use], [in_use, idle]):
        quote = pricing._find_catalog_price(_catalog(order), "AmazonVPC", ip_filters, units=("Hrs",))
        assert quote is not None and quote.sku == "INUSE"
    assert pricing._find_catalog_price(_catalog([in_use]), "AmazonVPC", ip_filters, units=("Hrs",)) is None
    different = {**idle, "amount": 0.006}
    assert pricing._find_catalog_price(_catalog([in_use, different]), "AmazonVPC", ip_filters, units=("Hrs",)) is None


def test_builder_only_keeps_zonal_nat_hours():
    from optimizemycosts.pricing.catalog_builder import _product_kind

    def product(usage_type, operation="NatGateway", region="us-east-1"):
        return {"productFamily": "NAT Gateway", "attributes": {
            "usagetype": usage_type, "operation": operation, "regionCode": region}}

    assert _product_kind(product("NatGateway-Hours"), "us-east-1") == "nat_gateway"
    assert _product_kind(product("EUC1-NatGateway-Hours", region="eu-central-1"), "eu-central-1") == "nat_gateway"
    assert _product_kind(product("RegionalNatGateway-Hours", "RegionalNatGateway"), "us-east-1") is None
    assert _product_kind(product("USE1-RegionalNatGateway-Hours", "TransitGatewayVPC"), "us-east-1") is None
    assert _product_kind(product("NatGateway-Bytes"), "us-east-1") is None


def write_schema(path, attributes_by_resource):
    path.write_text(json.dumps({
        "format_version": "1.0", "provider_schemas": {"registry.terraform.io/hashicorp/aws": {"resource_schemas": {
            name: {"block": {"attributes": {a: {} for a in attributes}}}
            for name, attributes in attributes_by_resource.items()
        }}},
    }))


def test_coverage_marks_only_fully_reviewed_models_verified(tmp_path):
    schema = tmp_path / "schema.json"
    resources = {name: full_attributes(name) for name in MODELS} | {"aws_instance": {"instance_type"}}
    write_schema(schema, resources)
    specs = ROOT / "specs"
    report = resource_model_coverage(schema, specs, REVIEWED_PROVIDER_VERSION, pricing=EvidencePricing(offline=True))
    rows = {row["resource_type"]: row for row in report["resources"]}
    assert report["counts"]["verified"] == len(MODELS)
    assert {n for n, r in rows.items() if r["status"] == "verified"} == set(MODELS)
    assert rows["aws_instance"]["status"] == "partial_model" and "validation" not in rows["aws_instance"]
    assert rows["aws_ebs_volume"]["model_evidence"] == "verified"
    assert report["provider_version_source"] == "caller-supplied (unverified)"

    resources["aws_ebs_volume"] = resources["aws_ebs_volume"] | {"new_arg"}
    write_schema(schema, resources)
    drifted = resource_model_coverage(schema, specs, REVIEWED_PROVIDER_VERSION, pricing=EvidencePricing(offline=True))
    rows = {row["resource_type"]: row for row in drifted["resources"]}
    assert drifted["counts"]["verified"] == len(MODELS) - 1
    assert rows["aws_ebs_volume"]["status"] == "partial_model"
    assert rows["aws_ebs_volume"]["validation"]["gates"]["attribute_review"]["unreviewed_attributes"] == ["new_arg"]


LOCK = '''provider "registry.terraform.io/hashicorp/aws" {
  version     = "6.74.0"
  constraints = "~> 6.0"
  hashes = ["h1:abc"]
}
'''


def test_lock_file_verifies_the_provider_version(tmp_path):
    lock = tmp_path / ".terraform.lock.hcl"
    lock.write_text(LOCK)
    assert provider_version_from_lock_file(lock) == "6.74.0"
    lock.write_text('provider "registry.terraform.io/hashicorp/random" {\n  version = "3.0.0"\n}\n')
    with pytest.raises(ValueError, match="does not pin"):
        provider_version_from_lock_file(lock)
    lock.write_text(LOCK)
    schema = tmp_path / "schema.json"
    write_schema(schema, {name: full_attributes(name) for name in MODELS})
    runner = CliRunner()
    ok = runner.invoke(app, ["catalog", "resource-coverage", str(schema), "--lock-file", str(lock)])
    assert ok.exit_code == 0, ok.output
    data = json.loads(ok.stdout)
    assert data["provider_version"] == "6.74.0" and data["provider_version_source"] == "lock-file"
    mismatch = runner.invoke(app, [
        "catalog", "resource-coverage", str(schema), "--lock-file", str(lock), "--provider-version", "6.73.0",
    ])
    assert mismatch.exit_code == 2 and "does not match" in mismatch.output

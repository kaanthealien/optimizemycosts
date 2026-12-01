"""Root-cause attribution must stay inside the evidence it cites."""

import json

import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.audit_root_causes import (
    ATHENA_SPARK_REGIONS,
    classify_mismatch,
    location_kind,
)
from optimizemycosts.pricing.model_audit import audit_usage_models
from optimizemycosts.pricing.offer_catalog import OfferCatalog

NO_MATCH = "usage_type_no_match"
SPARK = ("AmazonAthena", "monthly_spark_billable_dpu_hours")


@pytest.mark.parametrize(("code", "kind"), [
    ("us-east-1", "region"), ("us-gov-west-1", "region"), ("ap-southeast-6", "region"),
    ("il-central-1", "region"), ("mx-central-1", "region"),
    ("us-east-1-bog-1", "local-zone"), ("us-west-2-lax-1", "local-zone"),
    ("ap-southeast-1-han-1", "local-zone"),
    ("aws-other", "non-region"), ("global", "non-region"), (None, "unknown"), ("", "unknown"),
])
def test_location_kind(code, kind):
    assert location_kind(code) == kind


def test_athena_spark_is_explained_only_outside_documented_regions():
    cause = classify_mismatch(*SPARK, "eu-south-1", NO_MATCH)
    assert cause["code"] == "feature_not_offered_in_region"
    assert cause["evidence"] and cause["evidence"][0]["source"].startswith("https://docs.aws.amazon.com/")
    # A documented region that fails is a catalog problem and must not be explained away.
    assert "us-east-1" in ATHENA_SPARK_REGIONS
    assert classify_mismatch(*SPARK, "us-east-1", NO_MATCH) is None
    # Pseudo-locations are not Spark-unavailable regions.
    assert classify_mismatch(*SPARK, "aws-other", NO_MATCH) is None


def test_s3_local_zone_and_non_region_locations():
    storage = ("AmazonS3", "standard_storage_gb_month")
    assert classify_mismatch(*storage, "us-east-1-bog-1", NO_MATCH)["code"] == (
        "storage_class_not_published_in_local_zone"
    )
    assert classify_mismatch(*storage, "aws-other", NO_MATCH)["code"] == "non_provider_region_location"
    assert classify_mismatch("AmazonCloudWatch", "stored_gb_month", "us-west-2-lax-1", NO_MATCH)["code"] == (
        "non_provider_region_location"
    )
    # A real region must never be classified as a non-region location.
    assert classify_mismatch(*storage, "us-east-1", NO_MATCH) is None


def test_sns_fifo_govcloud_is_a_data_gap_not_a_missing_service():
    cause = classify_mismatch("AmazonSNS", "monthly_fifo_publish_requests", "us-gov-west-1", NO_MATCH)
    assert cause["code"] == "catalog_data_gap_service_available"
    assert "Do not reuse another region's price" in cause["action"]
    assert len(cause["evidence"]) == 2
    assert classify_mismatch("AmazonSNS", "monthly_fifo_publish_requests", "eu-west-1", NO_MATCH) is None


@pytest.mark.parametrize("reason_code", ["product_filters_no_match", "ambiguous_product", "catalog_unavailable"])
def test_only_absent_usage_types_are_classified(reason_code):
    assert classify_mismatch(*SPARK, "eu-south-1", reason_code) is None
    assert classify_mismatch(*SPARK, None, NO_MATCH) is None


def test_audit_attaches_diagnostics_and_marks_unexplained_rows_unclassified(tmp_path):
    class FixtureCatalog(OfferCatalog):
        def prices(self, service, region, **kwargs):
            products = [] if kwargs.get("attributes") or kwargs.get("usage_suffix") else [
                {"product": {"sku": "OTHER", "productFamily": "Fee",
                             "attributes": {"usagetype": "X-Other"}}}
            ]
            return {"products": products, "next_offset": None, "version": "v1",
                    "publication_date": "2026-01-02", "warnings": []}

    report = audit_usage_models(
        FixtureCatalog(cache_dir=tmp_path, offline=True),
        ["aws_athena_workgroup"], ["us-east-1", "eu-south-1"],
    )
    rows = {row["region"]: row for row in report["results"]
            if row["usage_field"] == "monthly_spark_billable_dpu_hours"}
    unexplained = rows["us-east-1"]
    assert unexplained["root_cause"]["code"] == "unclassified"
    assert unexplained["diagnostics"]["catalog_version"] == "v1"
    assert unexplained["diagnostics"]["usage_type_samples"] == ["X-Other"]
    assert unexplained["diagnostics"]["location_kind"] == "region"
    explained = rows["eu-south-1"]
    assert explained["root_cause"]["code"] == "feature_not_offered_in_region"
    assert report["root_cause_counts"]["feature_not_offered_in_region"] >= 1
    assert report["counts"]["compatible"] == 0


def test_estimate_marks_unmatched_usage_rule_unknown_instead_of_aborting(tmp_path, monkeypatch):
    from optimizemycosts.pricing import usage as usage_module
    from optimizemycosts.scanner import static_cost

    def not_found(*args, **kwargs):
        raise usage_module.CatalogProductNotFound("Expected exactly one AmazonSNS F-Request-Tier1 product.")

    monkeypatch.setattr(static_cost, "estimate_usage", not_found)
    (tmp_path / "main.tf").write_text(
        'provider "aws" {\n  region = "us-gov-west-1"\n}\n'
        'resource "aws_sns_topic" "fifo" {\n  name = "t.fifo"\n  fifo_topic = true\n}\n'
        'resource "aws_vpc" "v" {}\n'
    )
    usage = tmp_path / "usage.json"
    usage.write_text(json.dumps({"aws_sns_topic.fifo": {"monthly_fifo_publish_requests": 1000000}}))
    result = CliRunner().invoke(app, [
        "estimate", str(tmp_path), "--pricing-source", "aws-regional", "--offline",
        "--usage-file", str(usage), "--json",
    ])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    rows = {row["address"]: row for row in payload["resources"]}
    assert rows["aws_sns_topic.fifo"]["status"] == "unknown"
    assert rows["aws_sns_topic.fifo"]["monthly_usd"] is None
    assert "not zero" in rows["aws_sns_topic.fifo"]["reason"]
    assert rows["aws_vpc.v"]["status"] == "no-direct-charge"
    assert payload["cost_completeness"]["unknown_resources"] == ["aws_sns_topic.fifo"]
    assert payload["cost_completeness"]["is_complete"] is False


@pytest.mark.parametrize(("region", "priced"), [("us-east-1", True), ("eu-west-2", False), ("us-gov-west-1", False)])
def test_athena_pyspark_v3_is_priced_only_where_the_engine_is_documented(tmp_path, monkeypatch, region, priced):
    from optimizemycosts.scanner import static_cost

    monkeypatch.setattr(
        static_cost, "estimate_usage",
        lambda *args, **kwargs: (12.5, {"catalog_publication_date": "2026-01-01"}, []),
    )
    (tmp_path / "main.tf").write_text(
        f'provider "aws" {{\n  region = "{region}"\n}}\n'
        'resource "aws_athena_workgroup" "spark" {\n  name = "spark"\n'
        '  configuration { engine_version { selected_engine_version = "PySpark engine version 3" } }\n}\n'
    )
    usage = tmp_path / "usage.json"
    usage.write_text(json.dumps({"aws_athena_workgroup.spark": {"monthly_spark_billable_dpu_hours": 100}}))
    result = CliRunner().invoke(app, [
        "estimate", str(tmp_path), "--pricing-source", "aws-regional", "--offline",
        "--usage-file", str(usage), "--json",
    ])
    assert result.exit_code == 0, result.output
    row = json.loads(result.output)["resources"][0]
    if priced:
        assert row["monthly_usd"] == 12.5
    else:
        assert row["monthly_usd"] is None and row["status"] == "unknown"
        assert "not documented as available" in row["reason"]

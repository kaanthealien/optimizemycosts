"""Aurora provisioned instance hours, priced from the storage tier of the instance's cluster.

Expected rates come from the independently derived reference tables in price-evidence-tables.json.gz,
not from the bundled catalog or the project's selectors.
"""

import json
from decimal import Decimal

import pytest

from optimizemycosts.enrich import enrich_findings
from optimizemycosts.models import Category
from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.pricing.model_validation import load_evidence_tables
from optimizemycosts.report.completeness import plan_completeness
from optimizemycosts.scanner.static_cost import estimate_root_module
from optimizemycosts.scanner.terraform import TerraformPlanScanner

REGION = "eu-central-1"
TABLES = load_evidence_tables()["tables"]


def monthly(table: str, instance_class: str, engine_name: str, region: str = REGION) -> float:
    key = f"{instance_class}|{engine_name}"
    rows = {row[0]: row for row in TABLES[region][table]["rows"]}
    return round(float(Decimal(rows[key][2]) * 730), 2)


STANDARD = "aurora_standard_instance"
IO_OPTIMIZED = "aurora_io_optimized_instance"


def static_rows(tmp_path, source: str, region: str = REGION) -> dict:
    (tmp_path / "main.tf").write_text(f'provider "aws" {{\n  region = "{region}"\n}}\n{source}')
    result = estimate_root_module(tmp_path, PublicCatalogPricing(region=region, offline=True))
    return {row["address"]: row for row in result["resources"]}


def test_aurora_static_prices_instances_by_cluster_storage_tier(tmp_path):
    rows = static_rows(tmp_path, """
        resource "aws_rds_cluster" "standard" { engine = "aurora-mysql" }
        resource "aws_rds_cluster" "explicit" {
          engine       = "aurora-postgresql"
          storage_type = ""
        }
        resource "aws_rds_cluster" "optimized" {
          engine       = "aurora-postgresql"
          storage_type = "aurora-iopt1"
        }
        resource "aws_rds_cluster_instance" "pair" {
          count              = 2
          cluster_identifier = aws_rds_cluster.standard.id
          engine             = aws_rds_cluster.standard.engine
          instance_class     = "db.r6g.large"
        }
        resource "aws_rds_cluster_instance" "explicit" {
          cluster_identifier = aws_rds_cluster.explicit.id
          engine             = "aurora-postgresql"
          instance_class     = "db.r6g.xlarge"
        }
        resource "aws_rds_cluster_instance" "optimized" {
          cluster_identifier = aws_rds_cluster.optimized.id
          engine             = "aurora-postgresql"
          instance_class     = "db.r6g.xlarge"
        }
    """)
    expected = {
        "aws_rds_cluster_instance.pair": 2 * monthly(STANDARD, "db.r6g.large", "Aurora MySQL"),
        "aws_rds_cluster_instance.explicit": monthly(STANDARD, "db.r6g.xlarge", "Aurora PostgreSQL"),
        "aws_rds_cluster_instance.optimized": monthly(IO_OPTIMIZED, "db.r6g.xlarge", "Aurora PostgreSQL"),
    }
    for address, amount in expected.items():
        row = rows[address]
        assert row["status"] == "partial", (address, row["reason"])
        assert row["monthly_usd"] == pytest.approx(amount, abs=0.01), address
        assert {item["name"] for item in row["excluded_components"]} >= {"aurora_storage_and_io", "serverless_v2_capacity"}
    # I/O-Optimized instance hours cost more than Standard for the same class.
    assert monthly(IO_OPTIMIZED, "db.r6g.xlarge", "Aurora PostgreSQL") > monthly(STANDARD, "db.r6g.xlarge", "Aurora PostgreSQL")
    # The cluster itself is usage-based and stays unknown; it is never reported as free.
    assert rows["aws_rds_cluster.standard"]["status"] == "unknown"
    assert rows["aws_rds_cluster.standard"]["monthly_usd"] is None


def test_aurora_static_unmodeled_and_unlinked_instances_stay_unknown(tmp_path):
    rows = static_rows(tmp_path, """
        resource "aws_rds_cluster" "main" { engine = "aurora-mysql" }
        resource "aws_rds_cluster" "var_storage" {
          engine       = "aurora-mysql"
          storage_type = var.storage_type
        }
        resource "aws_rds_cluster" "serverless_v1" {
          engine      = "aurora-mysql"
          engine_mode = "serverless"
        }
        resource "aws_rds_cluster" "limitless" {
          engine                   = "aurora-postgresql"
          cluster_scalability_type = "limitless"
        }
        resource "aws_rds_cluster" "legacy" { engine = "aurora" }
        resource "aws_rds_cluster" "mysql" { engine = "mysql" }
        resource "aws_rds_cluster" "off" {
          count  = 0
          engine = "aurora-mysql"
        }
        resource "aws_rds_cluster_instance" "serverless_v2" {
          cluster_identifier = aws_rds_cluster.main.id
          engine             = "aurora-mysql"
          instance_class     = "db.serverless"
        }
        resource "aws_rds_cluster_instance" "var_class" {
          cluster_identifier = aws_rds_cluster.main.id
          engine             = "aurora-mysql"
          instance_class     = var.instance_class
        }
        resource "aws_rds_cluster_instance" "wrong_engine" {
          cluster_identifier = aws_rds_cluster.main.id
          engine             = "aurora-postgresql"
          instance_class     = "db.r6g.large"
        }
        resource "aws_rds_cluster_instance" "literal_cluster" {
          cluster_identifier = "my-cluster"
          engine             = "aurora-mysql"
          instance_class     = "db.r6g.large"
        }
        resource "aws_rds_cluster_instance" "missing_cluster" {
          cluster_identifier = aws_rds_cluster.nowhere.id
          engine             = "aurora-mysql"
          instance_class     = "db.r6g.large"
        }
        resource "aws_rds_cluster_instance" "var_storage" {
          cluster_identifier = aws_rds_cluster.var_storage.id
          engine             = "aurora-mysql"
          instance_class     = "db.r6g.large"
        }
        resource "aws_rds_cluster_instance" "serverless_v1" {
          cluster_identifier = aws_rds_cluster.serverless_v1.id
          engine             = "aurora-mysql"
          instance_class     = "db.r6g.large"
        }
        resource "aws_rds_cluster_instance" "limitless" {
          cluster_identifier = aws_rds_cluster.limitless.id
          engine             = "aurora-postgresql"
          instance_class     = "db.r6g.large"
        }
        resource "aws_rds_cluster_instance" "legacy" {
          cluster_identifier = aws_rds_cluster.legacy.id
          engine             = "aurora"
          instance_class     = "db.r6g.large"
        }
        resource "aws_rds_cluster_instance" "plain_mysql" {
          cluster_identifier = aws_rds_cluster.mysql.id
          engine             = "mysql"
          instance_class     = "db.r6g.large"
        }
        resource "aws_rds_cluster_instance" "cluster_off" {
          cluster_identifier = aws_rds_cluster.off.id
          engine             = "aurora-mysql"
          instance_class     = "db.r6g.large"
        }
    """)
    for name in (
        "serverless_v2", "var_class", "wrong_engine", "literal_cluster", "missing_cluster", "var_storage",
        "serverless_v1", "limitless", "legacy", "plain_mysql", "cluster_off",
    ):
        row = rows[f"aws_rds_cluster_instance.{name}"]
        assert row["status"] == "unknown" and row["monthly_usd"] is None, (name, row["reason"])
    assert rows["aws_rds_cluster.off"]["status"] == "not-created"


# ------------------------------------------------------------------ plan path

def plan_change(address, actions, before, after, **flags):
    resource_type = address.split(".")[-2] if "." in address else address
    change = {"actions": actions, "before": before, "after": after, **flags}
    return {"address": address, "mode": "managed", "type": resource_type, "change": change}


def configuration(*resources):
    return {"root_module": {"resources": [
        {"address": address, "type": address.split(".")[-2], "expressions": expressions}
        for address, expressions in resources
    ]}}


def link(cluster: str, *, index: str = ""):
    base = f"aws_rds_cluster.{cluster}{index}"
    return {"cluster_identifier": {"references": [f"{base}.id", base, f"aws_rds_cluster.{cluster}"]}}


def plan_findings(tmp_path, changes, config):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"format_version": "1.2", "resource_changes": changes, "configuration": config}))
    findings = TerraformPlanScanner(region=REGION).scan([path])
    enrich_findings(findings, PublicCatalogPricing(region=REGION, offline=True))
    return {f.resource_name: f for f in findings if f.category == Category.COST_CHANGE}, findings


def instance(instance_class="db.r6g.large", engine="aurora-mysql", **extra):
    return {"instance_class": instance_class, "engine": engine, "cluster_identifier": None, **extra}


def cluster(engine="aurora-mysql", storage_type=None, **extra):
    return {"engine": engine, "storage_type": storage_type, "engine_mode": "provisioned",
            "scaling_configuration": [], "cluster_scalability_type": None, "db_cluster_instance_class": None, **extra}


def test_aurora_plan_prices_instances_by_cluster_storage_tier(tmp_path):
    config = configuration(
        ("aws_rds_cluster.std", {"engine": {"constant_value": "aurora-mysql"}}),
        ("aws_rds_cluster.io", {"engine": {"constant_value": "aurora-postgresql"},
                                "storage_type": {"constant_value": "aurora-iopt1"}}),
        ("aws_rds_cluster.counted", {"engine": {"constant_value": "aurora-mysql"}}),
        ("aws_rds_cluster_instance.a", link("std")),
        ("aws_rds_cluster_instance.b", link("io")),
        ("aws_rds_cluster_instance.c", link("counted", index="[0]")),
    )
    by_name, findings = plan_findings(tmp_path, [
        # storage_type is computed when omitted, so it is unknown in the plan; the documented default applies.
        plan_change("aws_rds_cluster.std", ["create"], None, cluster(), after_unknown={"storage_type": True}),
        plan_change("aws_rds_cluster.io", ["create"], None, cluster("aurora-postgresql", "aurora-iopt1")),
        # The cluster of the deleted instance already exists and is unchanged.
        plan_change("aws_rds_cluster.counted[0]", ["no-op"], cluster(storage_type="aurora"),
                    cluster(storage_type="aurora")),
        plan_change("aws_rds_cluster_instance.a[0]", ["create"], None, instance()),
        plan_change("aws_rds_cluster_instance.a[1]", ["create"], None, instance("db.r6g.xlarge")),
        plan_change("aws_rds_cluster_instance.b", ["create"], None, instance(engine="aurora-postgresql")),
        plan_change("aws_rds_cluster_instance.c", ["delete"], instance(), None),
    ], config)
    assert by_name["aws_rds_cluster_instance.a[0]"].optimized_monthly_cost == monthly(STANDARD, "db.r6g.large", "Aurora MySQL")
    assert by_name["aws_rds_cluster_instance.a[1]"].optimized_monthly_cost == monthly(STANDARD, "db.r6g.xlarge", "Aurora MySQL")
    assert by_name["aws_rds_cluster_instance.b"].optimized_monthly_cost == monthly(
        IO_OPTIMIZED, "db.r6g.large", "Aurora PostgreSQL")
    deleted = by_name["aws_rds_cluster_instance.c"]
    assert (deleted.current_monthly_cost, deleted.optimized_monthly_cost) == (
        monthly(STANDARD, "db.r6g.large", "Aurora MySQL"), 0.0)
    quote = by_name["aws_rds_cluster_instance.b"].meta["catalog_pricing"]["after"]
    assert quote["quantity"] == 730 and quote["sku"]
    assert by_name["aws_rds_cluster_instance.b"].meta["excluded_components"]
    # The clusters themselves have no price model; they are reported, never counted as free.
    assert plan_completeness(findings, 0)["counts"]["unknown"] == 2


def test_aurora_plan_cluster_storage_change_reprices_unchanged_instances(tmp_path):
    config = configuration(
        ("aws_rds_cluster.main", {"engine": {"constant_value": "aurora-mysql"},
                                  "storage_type": {"constant_value": "aurora-iopt1"}}),
        ("aws_rds_cluster_instance.a", link("main")),
    )
    by_name, _ = plan_findings(tmp_path, [
        plan_change("aws_rds_cluster.main", ["update"], cluster(storage_type="aurora"),
                    cluster(storage_type="aurora-iopt1")),
        # The instance itself does not change.
        plan_change("aws_rds_cluster_instance.a", ["no-op"], instance(), instance()),
    ], config)
    finding = by_name["aws_rds_cluster_instance.a"]
    assert finding.current_monthly_cost == monthly(STANDARD, "db.r6g.large", "Aurora MySQL")
    assert finding.optimized_monthly_cost == monthly(IO_OPTIMIZED, "db.r6g.large", "Aurora MySQL")
    assert finding.estimated_monthly_change > 0
    # An unchanged instance of an unchanged cluster produces no finding.
    by_name, _ = plan_findings(tmp_path, [
        plan_change("aws_rds_cluster.main", ["no-op"], cluster(storage_type="aurora"), cluster(storage_type="aurora")),
        plan_change("aws_rds_cluster_instance.a", ["no-op"], instance(), instance()),
    ], config)
    assert "aws_rds_cluster_instance.a" not in by_name


def test_aurora_plan_unlinked_unknown_and_unmodeled_stay_unknown(tmp_path):
    std = {"engine": {"constant_value": "aurora-mysql"}}
    config = configuration(
        ("aws_rds_cluster.std", std),
        ("aws_rds_cluster.var_storage", {**std, "storage_type": {"references": ["var.storage_type"]}}),
        ("aws_rds_cluster.serverless_v1", std),
        ("aws_rds_cluster.limitless", std),
        ("aws_rds_cluster.legacy", {"engine": {"constant_value": "aurora"}}),
        ("aws_rds_cluster.no_expressions_for_default", std),
        ("aws_rds_cluster_instance.missing", link("nowhere")),
        ("aws_rds_cluster_instance.literal", {"cluster_identifier": {"constant_value": "my-cluster"}}),
        ("aws_rds_cluster_instance.sv2", link("std")),
        ("aws_rds_cluster_instance.class_unknown", link("std")),
        ("aws_rds_cluster_instance.engine_mismatch", link("std")),
        ("aws_rds_cluster_instance.var_storage", link("var_storage")),
        ("aws_rds_cluster_instance.serverless_v1", link("serverless_v1")),
        ("aws_rds_cluster_instance.limitless", link("limitless")),
        ("aws_rds_cluster_instance.legacy", link("legacy")),
        ("aws_rds_cluster_instance.two_clusters", {"cluster_identifier": {"references": [
            "aws_rds_cluster.std", "aws_rds_cluster.var_storage"]}}),
    )
    known = cluster()
    by_name, findings = plan_findings(tmp_path, [
        plan_change("aws_rds_cluster.std", ["create"], None, known, after_unknown={"storage_type": True}),
        plan_change("aws_rds_cluster.var_storage", ["create"], None, cluster(),
                    after_unknown={"storage_type": True}),
        plan_change("aws_rds_cluster.serverless_v1", ["create"], None,
                    cluster(engine_mode="serverless", scaling_configuration=[{"min_capacity": 2}]),
                    after_unknown={"storage_type": True}),
        plan_change("aws_rds_cluster.limitless", ["create"], None,
                    cluster("aurora-postgresql", cluster_scalability_type="limitless"),
                    after_unknown={"storage_type": True}),
        plan_change("aws_rds_cluster.legacy", ["create"], None, cluster("aurora"),
                    after_unknown={"storage_type": True}),
        plan_change("aws_rds_cluster_instance.missing", ["create"], None, instance()),
        plan_change("aws_rds_cluster_instance.literal", ["create"], None, instance(cluster_identifier="my-cluster")),
        plan_change("aws_rds_cluster_instance.sv2", ["create"], None, instance("db.serverless")),
        plan_change("aws_rds_cluster_instance.class_unknown", ["create"], None, instance(instance_class=None),
                    after_unknown={"instance_class": True}),
        plan_change("aws_rds_cluster_instance.engine_mismatch", ["create"], None, instance(engine="aurora-postgresql")),
        plan_change("aws_rds_cluster_instance.var_storage", ["create"], None, instance()),
        plan_change("aws_rds_cluster_instance.serverless_v1", ["create"], None, instance()),
        plan_change("aws_rds_cluster_instance.limitless", ["create"], None, instance(engine="aurora-postgresql")),
        plan_change("aws_rds_cluster_instance.legacy", ["create"], None, instance(engine="aurora")),
        plan_change("aws_rds_cluster_instance.two_clusters", ["create"], None, instance()),
    ], config)
    names = [
        "missing", "literal", "sv2", "class_unknown", "engine_mismatch", "var_storage", "serverless_v1",
        "limitless", "legacy", "two_clusters",
    ]
    for name in names:
        finding = by_name[f"aws_rds_cluster_instance.{name}"]
        assert finding.optimized_monthly_cost is None, name
    unknown = plan_completeness(findings, 0)["unknown_resources"]
    assert all(f"aws_rds_cluster_instance.{name}" in unknown for name in names)


def test_aurora_plan_unconfigured_default_is_not_assumed_without_configuration(tmp_path):
    # Without configuration expressions the omission of storage_type cannot be proven.
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"format_version": "1.2", "resource_changes": [
        plan_change("aws_rds_cluster.std", ["create"], None, cluster(), after_unknown={"storage_type": True}),
        plan_change("aws_rds_cluster_instance.a", ["create"], None, instance()),
    ]}))
    findings = TerraformPlanScanner(region=REGION).scan([path])
    enrich_findings(findings, PublicCatalogPricing(region=REGION, offline=True))
    priced = [f for f in findings if f.resource_type == "aws_rds_cluster_instance"]
    assert priced and all(f.optimized_monthly_cost is None for f in priced)


def test_aurora_static_null_storage_type_is_omitted_and_each_mixes_with_variables(tmp_path):
    # The shape of the terraform-aws-modules/rds-aurora module: a variable that is null, a for_each map and
    # try(coalesce(each.value.x, var.y), null) mixing both scopes.
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text("""
        variable "storage_type" { default = null }
        variable "cluster_instance_class" { default = "db.r6g.large" }
        variable "instances" { default = {} }
        resource "aws_rds_cluster" "this" {
          count        = 1
          engine       = "aurora-mysql"
          storage_type = var.storage_type
        }
        resource "aws_rds_cluster_instance" "this" {
          for_each           = var.instances
          cluster_identifier = aws_rds_cluster.this[0].id
          engine             = "aurora-mysql"
          instance_class     = try(coalesce(each.value.instance_class, var.cluster_instance_class), null)
        }
    """)
    (tmp_path / "main.tf").write_text(f'''
        provider "aws" {{ region = "{REGION}" }}
        module "db" {{
          source    = "./module"
          instances = {{
            first  = {{ instance_class = "db.r6g.xlarge" }}
            second = {{ instance_class = null }}
          }}
        }}
    ''')
    result = estimate_root_module(tmp_path, PublicCatalogPricing(region=REGION, offline=True))
    rows = {row["address"]: row for row in result["resources"]}
    assert rows['module.db.aws_rds_cluster_instance.this["first"]']["monthly_usd"] == monthly(
        STANDARD, "db.r6g.xlarge", "Aurora MySQL")
    assert rows['module.db.aws_rds_cluster_instance.this["second"]']["monthly_usd"] == monthly(
        STANDARD, "db.r6g.large", "Aurora MySQL")

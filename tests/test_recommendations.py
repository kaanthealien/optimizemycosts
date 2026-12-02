"""Recommendation rules on static estimates, priced with the bundled catalog."""
import pytest

from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.recommendations import non_production_evidence
from optimizemycosts.scanner.static_cost import estimate_root_module

REGION = "eu-central-1"


def estimate(tmp_path, source: str) -> dict:
    (tmp_path / "main.tf").write_text(f'provider "aws" {{\n  region = "{REGION}"\n}}\n{source}')
    return estimate_root_module(tmp_path, PublicCatalogPricing(region=REGION, offline=True))


def rows(tmp_path, source: str) -> dict:
    return {row["address"]: row for row in estimate(tmp_path, source)["resources"]}


def by_id(row: dict) -> dict:
    return {r["id"]: r for r in row.get("recommendations", [])}


def assert_cheaper(row: dict, recommendation: dict) -> None:
    assert recommendation["alternative_monthly_usd"] < row["monthly_usd"]
    assert recommendation["monthly_savings_usd"] == round(row["monthly_usd"] - recommendation["alternative_monthly_usd"], 2)
    assert recommendation["documentation_url"].startswith("https://")
    assert recommendation["limitations"]


def test_graviton_and_current_generation_alternatives_are_priced_with_the_same_model(tmp_path):
    result = rows(tmp_path, """
        resource "aws_instance" "old" { instance_type = "m4.large" }
        resource "aws_db_instance" "db" {
          instance_class = "db.m5.large"
          engine         = "postgres"
        }
        resource "aws_elasticache_replication_group" "cache" {
          node_type          = "cache.m5.large"
          engine             = "redis"
          num_cache_clusters = 2
        }
        resource "aws_opensearch_domain" "search" {
          cluster_config {
            instance_type  = "r5.large.search"
            instance_count = 2
          }
        }
    """)
    ec2 = result["aws_instance.old"]
    assert {"ec2-graviton", "ec2-current-generation"} <= set(by_id(ec2))
    for recommendation in by_id(ec2).values():
        assert_cheaper(ec2, recommendation)
    assert by_id(ec2)["ec2-graviton"]["alternative"] == "m7g.large"
    for address, rule in (
        ("aws_db_instance.db", "rds-graviton"),
        ("aws_elasticache_replication_group.cache", "elasticache-graviton"),
        ("aws_opensearch_domain.search", "opensearch-graviton"),
    ):
        row = result[address]
        assert row["status"] == "partial", (address, row["reason"])
        recommendation = by_id(row)[rule]
        assert recommendation["kind"] == "price"
        assert_cheaper(row, recommendation)
    assert by_id(result["aws_db_instance.db"])["rds-graviton"]["alternative"] == "db.m7g.large"


def test_no_recommendation_without_a_cheaper_catalog_price(tmp_path):
    result = rows(tmp_path, """
        resource "aws_instance" "graviton" { instance_type = "m7g.large" }
        resource "aws_instance" "unknown" { instance_type = var.size }
        resource "aws_ebs_volume" "gp3" {
          type = "gp3"
          size = 100
        }
    """)
    for row in result.values():
        assert "recommendations" not in row, row["address"]


def test_non_production_multi_az_is_conditional_and_production_hints_win(tmp_path):
    result = rows(tmp_path, """
        resource "aws_db_instance" "dev" {
          instance_class = "db.t4g.medium"
          engine         = "mysql"
          multi_az       = true
        }
        resource "aws_db_instance" "dev_but_prod_tag" {
          instance_class = "db.t4g.medium"
          engine         = "mysql"
          multi_az       = true
          tags           = { Environment = "production" }
        }
        resource "aws_db_instance" "orders" {
          instance_class = "db.t4g.medium"
          engine         = "mysql"
          multi_az       = true
        }
    """)
    dev = result["aws_db_instance.dev"]
    recommendation = by_id(dev)["rds-non-production-multi-az"]
    assert recommendation["kind"] == "conditional" and "dev" in recommendation["evidence"]
    assert_cheaper(dev, recommendation)
    assert "rds-non-production-multi-az" not in by_id(result["aws_db_instance.dev_but_prod_tag"])
    assert "rds-non-production-multi-az" not in by_id(result["aws_db_instance.orders"])


def test_non_production_evidence_reads_unit_paths_and_environment_tags():
    assert non_production_evidence("live/staging/eu-central-1/db::aws_db_instance.main", {})
    assert non_production_evidence("aws_db_instance.main", {"tags": {"Environment": "qa"}}) == "tag Environment = qa"
    assert non_production_evidence("live/prod::aws_db_instance.dev", {}) is None
    assert non_production_evidence("aws_db_instance.main", {"tags": {"Environment": "${var.env}"}}) is None
    # Words that merely contain a token (for example "devices") are not evidence.
    assert non_production_evidence("aws_db_instance.devices", {}) is None


def test_several_nat_gateways_in_a_non_production_unit(tmp_path):
    unit = tmp_path / "live" / "dev"
    unit.mkdir(parents=True)
    (unit / "main.tf").write_text(f"""
        provider "aws" {{ region = "{REGION}" }}
        resource "aws_nat_gateway" "per_az" {{ count = 3 }}
    """)
    (tmp_path / "live" / "dev" / "terragrunt.hcl").write_text("")
    result = estimate_root_module(tmp_path / "live", PublicCatalogPricing(region=REGION, offline=True))
    row = next(r for r in result["resources"] if r["resource_type"] == "aws_nat_gateway")
    recommendation = by_id(row)["nat-single-non-production"]
    assert recommendation["kind"] == "conditional"
    assert recommendation["monthly_savings_usd"] == round(row["monthly_usd"] * 2 / 3, 2)


def test_interface_endpoint_for_s3_points_to_the_free_gateway(tmp_path):
    result = rows(tmp_path, """
        resource "aws_vpc_endpoint" "s3" {
          vpc_endpoint_type = "Interface"
          service_name      = "com.amazonaws.eu-central-1.s3"
          subnet_ids        = ["a", "b"]
        }
        resource "aws_vpc_endpoint" "ecr" {
          vpc_endpoint_type = "Interface"
          service_name      = "com.amazonaws.eu-central-1.ecr.api"
          subnet_ids        = ["a"]
        }
    """)
    s3 = result["aws_vpc_endpoint.s3"]
    recommendation = by_id(s3)["vpc-endpoint-s3-gateway"]
    assert recommendation["alternative_monthly_usd"] == 0.0
    assert recommendation["monthly_savings_usd"] == s3["monthly_usd"]
    assert "recommendations" not in result["aws_vpc_endpoint.ecr"]


def test_fargate_service_alternative_uses_the_arm64_rate(tmp_path):
    result = rows(tmp_path, """
        resource "aws_ecs_task_definition" "app" {
          family = "app"
          cpu    = "512"
          memory = "1024"
        }
        resource "aws_ecs_service" "app" {
          launch_type     = "FARGATE"
          desired_count   = 2
          task_definition = aws_ecs_task_definition.app.arn
        }
    """)
    row = result["aws_ecs_service.app"]
    recommendation = by_id(row)["fargate-arm64"]
    assert_cheaper(row, recommendation)


@pytest.mark.parametrize(("source", "rule", "expected"), [
    ('resource "aws_cloudwatch_log_group" "a" {}', "log-group-retention", True),
    ('resource "aws_cloudwatch_log_group" "a" { retention_in_days = 30 }', "log-group-retention", False),
    # Resources that are not created, or whose count is unresolved, get no advice.
    ('resource "aws_cloudwatch_log_group" "a" { count = 0 }', "log-group-retention", False),
    ('resource "aws_cloudwatch_log_group" "a" { count = var.n }', "log-group-retention", False),
    ('resource "aws_lambda_function" "a" { function_name = "a" }', "lambda-arm64", True),
    ('resource "aws_lambda_function" "a" { architectures = ["arm64"] }', "lambda-arm64", False),
    ('resource "aws_ebs_volume" "a" {\n type = "io1"\n size = 10\n }', "ebs-io1", True),
])
def test_configuration_rules_name_a_pattern_without_inventing_an_amount(tmp_path, source, rule, expected):
    row = next(iter(rows(tmp_path, source).values()))
    recommendation = by_id(row).get(rule)
    assert (recommendation is not None) is expected
    if recommendation:
        assert recommendation["kind"] == "configuration"
        assert recommendation["alternative_monthly_usd"] is None and recommendation["monthly_savings_usd"] is None
        # A configuration rule never prices an unknown resource.
        assert row["monthly_usd"] is None or row["status"] != "unknown"


def test_summary_counts_the_largest_saving_per_resource_only(tmp_path):
    result = estimate(tmp_path, 'resource "aws_instance" "old" { instance_type = "m4.large" }')
    row = result["resources"][0]
    savings = [r["monthly_savings_usd"] for r in row["recommendations"]]
    assert len(savings) == 2
    assert result["recommendation_summary"]["price_monthly_savings_usd"] == max(savings)
    assert result["recommendation_summary"]["count"] == 2

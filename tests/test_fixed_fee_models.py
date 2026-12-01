"""Fixed-fee models: KMS keys, Secrets Manager secrets, CloudWatch metric alarms and VPC endpoints.

Static estimates use the bundled catalog and are checked against the independently derived
reference rates in price-evidence.json.
"""
import json
from decimal import Decimal
from pathlib import Path

import pytest

from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.scanner.static_cost import estimate_root_module

EVIDENCE = json.loads(
    (Path(__file__).resolve().parents[1] / "src/optimizemycosts/data/price-evidence.json").read_text()
)
REGIONS = ("eu-central-1", "us-east-1", "ap-southeast-1")


def rate(region: str, name: str) -> Decimal:
    for offer in EVIDENCE["regions"][region]:
        if name in offer["components"]:
            return Decimal(offer["components"][name]["candidates"][0]["usd"])
    raise KeyError(name)


def static_rows(tmp_path, source: str, region: str) -> dict:
    (tmp_path / "main.tf").write_text(f'provider "aws" {{\n  region = "{region}"\n}}\n{source}')
    result = estimate_root_module(tmp_path, PublicCatalogPricing(region=region, offline=True))
    return {row["address"]: row for row in result["resources"]}


@pytest.mark.parametrize("region", REGIONS)
def test_fixed_fee_models_price_one_unit_per_resource(tmp_path, region):
    rows = static_rows(tmp_path, """
        resource "aws_kms_key" "keys" {
          count               = 3
          enable_key_rotation = true
        }
        resource "aws_secretsmanager_secret" "db" { name = "db" }
        resource "aws_cloudwatch_metric_alarm" "cpu" {
          metric_name = "CPUUtilization"
          namespace   = "AWS/EC2"
          period      = 300
        }
        resource "aws_cloudwatch_metric_alarm" "fast" {
          metric_name = "Latency"
          namespace   = "Custom"
          period      = 10
        }
        resource "aws_vpc_endpoint" "ecr" {
          vpc_endpoint_type = "Interface"
          service_name      = "com.amazonaws.example.ecr.api"
          subnet_ids        = [var.a, var.b, var.c]
        }
    """, region)
    expected = {
        # count = 3 is one row priced for three keys.
        "aws_kms_key.keys": rate(region, "kms_key_month") * 3,
        "aws_secretsmanager_secret.db": rate(region, "secretsmanager_secret_month"),
        "aws_cloudwatch_metric_alarm.cpu": rate(region, "cloudwatch_alarm_standard_month"),
        "aws_cloudwatch_metric_alarm.fast": rate(region, "cloudwatch_alarm_high_resolution_month"),
        # One network interface per subnet; the subnet IDs themselves need not be resolved.
        "aws_vpc_endpoint.ecr": rate(region, "vpc_interface_endpoint_hours") * 730 * 3,
    }
    for address, amount in expected.items():
        row = rows[address]
        assert row["status"] == "partial", (address, row["reason"])
        assert row["monthly_usd"] == round(float(amount), 2), address
        assert row["excluded_components"], address
    assert rows["aws_kms_key.keys"]["catalog_pricing"]["quantity"] == 3


def test_fixed_fee_models_match_independent_evidence():
    # The bundled catalog and the independent offer-file evidence agree for every bundled region.
    pairs = {
        "kms_key": "kms_key_month",
        "secretsmanager_secret": "secretsmanager_secret_month",
        "cloudwatch_alarm_standard": "cloudwatch_alarm_standard_month",
        "cloudwatch_alarm_high_resolution": "cloudwatch_alarm_high_resolution_month",
        "vpc_interface_endpoint": "vpc_interface_endpoint_hours",
    }
    for region in EVIDENCE["regions"]:
        pricing = PublicCatalogPricing(region=region, offline=True)
        for kind, component in pairs.items():
            quote = pricing.fixed_fee_quote(kind, region)
            assert quote is not None, (region, kind)
            assert Decimal(str(quote.amount)) == rate(region, component), (region, kind)
    assert PublicCatalogPricing(region="us-east-1", offline=True).fixed_fee_quote("unknown_kind") is None


def test_fixed_fee_unmodeled_variants_stay_unknown(tmp_path):
    rows = static_rows(tmp_path, """
        resource "aws_secretsmanager_secret" "replicated" {
          replica { region = "us-west-2" }
        }
        resource "aws_secretsmanager_secret" "partner" { type = "SalesforceClientSecret" }
        resource "aws_cloudwatch_metric_alarm" "math" {
          metric_query {
            id         = "e1"
            expression = "m1 + m2"
          }
        }
        resource "aws_cloudwatch_metric_alarm" "anomaly" {
          metric_name         = "CPUUtilization"
          period              = 60
          threshold_metric_id = "ad1"
        }
        resource "aws_cloudwatch_metric_alarm" "dynamic_period" {
          metric_name = "CPUUtilization"
          period      = var.period
        }
        resource "aws_cloudwatch_metric_alarm" "odd_period" {
          metric_name = "CPUUtilization"
          period      = 45
        }
    """, "eu-central-1")
    for address in (
        "aws_secretsmanager_secret.replicated", "aws_secretsmanager_secret.partner",
        "aws_cloudwatch_metric_alarm.math", "aws_cloudwatch_metric_alarm.anomaly",
        "aws_cloudwatch_metric_alarm.dynamic_period", "aws_cloudwatch_metric_alarm.odd_period",
    ):
        assert rows[address]["status"] == "unknown" and rows[address]["monthly_usd"] is None, address


def test_vpc_endpoint_gateway_is_free_and_interface_bills_per_subnet(tmp_path):
    rows = static_rows(tmp_path, """
        resource "aws_vpc_endpoint" "s3_default" { service_name = "com.amazonaws.eu-central-1.s3" }
        resource "aws_vpc_endpoint" "dynamodb" {
          vpc_endpoint_type = "Gateway"
          service_name      = "com.amazonaws.eu-central-1.dynamodb"
        }
        resource "aws_vpc_endpoint" "two_azs" {
          vpc_endpoint_type = "Interface"
          subnet_ids        = ["subnet-a", "subnet-b"]
        }
        resource "aws_vpc_endpoint" "gateway_dynamic" {
          vpc_endpoint_type = "Gateway"
          dynamic "dns_options" {
            for_each = [1]
            content { dns_record_ip_type = "ipv4" }
          }
        }
        resource "aws_codedeploy_deployment_group" "maybe_onprem" {
          dynamic "on_premises_instance_tag_filter" {
            for_each = var.filters
            content { key = "k" }
          }
        }
        resource "aws_vpc_endpoint" "no_subnets" { vpc_endpoint_type = "Interface" }
        resource "aws_vpc_endpoint" "dynamic_type" {
          vpc_endpoint_type = var.type
          subnet_ids        = ["subnet-a"]
        }
        resource "aws_vpc_endpoint" "gwlb" {
          vpc_endpoint_type = "GatewayLoadBalancer"
          subnet_ids        = ["subnet-a"]
        }
        resource "aws_vpc_endpoint" "resource" {
          vpc_endpoint_type          = "Interface"
          subnet_ids                 = ["subnet-a"]
          resource_configuration_arn = "arn:aws:vpc-lattice:eu-central-1:123456789012:resourceconfiguration/x"
        }
    """, "eu-central-1")
    # A dynamic block the free rule does not inspect keeps a gateway endpoint free; a dynamic block
    # that could add a billed configuration (on-premises deployments) does not.
    assert rows["aws_codedeploy_deployment_group.maybe_onprem"]["status"] == "unknown"
    for address in ("aws_vpc_endpoint.s3_default", "aws_vpc_endpoint.dynamodb", "aws_vpc_endpoint.gateway_dynamic"):
        assert rows[address]["status"] == "no-direct-charge" and rows[address]["monthly_usd"] == 0.0
        assert "gateway-endpoints" in rows[address]["documentation_url"]
    assert rows["aws_vpc_endpoint.two_azs"]["monthly_usd"] == round(
        float(rate("eu-central-1", "vpc_interface_endpoint_hours") * 730 * 2), 2,
    )
    for address in (
        "aws_vpc_endpoint.no_subnets", "aws_vpc_endpoint.dynamic_type",
        "aws_vpc_endpoint.gwlb", "aws_vpc_endpoint.resource",
    ):
        assert rows[address]["status"] == "unknown" and rows[address]["monthly_usd"] is None, address

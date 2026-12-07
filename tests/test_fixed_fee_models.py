"""Fixed-fee models for keys, alarms, endpoints, Site-to-Site VPN and Transit Gateway attachments.

Static estimates use the bundled catalog and are checked against the independently derived
reference rates in price-evidence.json.
"""
import json
from decimal import Decimal
from pathlib import Path

import pytest

from optimizemycosts.enrich import enrich_findings
from optimizemycosts.models import Category
from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.report.completeness import plan_completeness
from optimizemycosts.scanner.static_cost import estimate_root_module
from optimizemycosts.scanner.terraform import TerraformPlanScanner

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
        resource "aws_cloudwatch_composite_alarm" "rollup" {
          alarm_name = "rollup"
          alarm_rule = "ALARM(cpu) OR ALARM(fast)"
        }
        resource "aws_cloudwatch_dashboard" "ops" {
          dashboard_name = "ops"
          dashboard_body = "{}"
        }
        resource "aws_route53_zone" "primary" {
          name = "example.com"
        }
        resource "aws_route53_health_check" "calc" {
          type = "CALCULATED"
        }
        resource "aws_route53_health_check" "cw" {
          type = "CLOUDWATCH_METRIC"
        }
        resource "aws_route53_health_check" "http_unknown" {
          type = "HTTPS"
          fqdn = "example.com"
        }
        resource "aws_route53profiles_profile" "dns" {
          name = "dns-profile"
        }
        resource "aws_wafv2_web_acl" "regional" {
          name  = "regional"
          scope = "REGIONAL"
        }
        resource "aws_wafv2_web_acl" "cloudfront" {
          name  = "cf"
          scope = "CLOUDFRONT"
        }
        resource "aws_wafv2_web_acl" "unknown_scope" {
          name  = "dyn"
          scope = var.scope
        }
        resource "aws_dynamodb_table" "provisioned" {
          name           = "orders"
          read_capacity  = 20
          write_capacity = 10
        }
        resource "aws_dynamodb_table" "on_demand" {
          name         = "events"
          billing_mode = "PAY_PER_REQUEST"
        }
        resource "aws_dynamodb_table" "with_gsi" {
          name           = "indexed"
          read_capacity  = 10
          write_capacity = 10
          global_secondary_index {
            name            = "by-date"
            hash_key        = "date"
            projection_type = "ALL"
          }
        }
        resource "aws_elasticache_cluster" "cache" {
          cluster_id      = "cache"
          engine          = "redis"
          node_type       = "cache.t3.micro"
          num_cache_nodes = 2
        }
        resource "aws_elasticache_cluster" "member" {
          cluster_id           = "member"
          engine               = "redis"
          node_type            = "cache.t3.micro"
          num_cache_nodes      = 1
          replication_group_id = "rg-1"
        }
        resource "aws_mq_broker" "rabbit" {
          broker_name        = "rabbit"
          engine_type        = "RabbitMQ"
          host_instance_type = "mq.m5.large"
        }
        resource "aws_mq_broker" "crdr" {
          broker_name           = "crdr"
          engine_type           = "ActiveMQ"
          host_instance_type    = "mq.m5.large"
          data_replication_mode = "CRDR"
        }
        resource "aws_launch_template" "web" {
          name          = "web"
          instance_type = "m5.large"
        }
        resource "aws_autoscaling_group" "web" {
          desired_capacity = 3
          min_size         = 1
          max_size         = 5
          launch_template {
            id = aws_launch_template.web.id
          }
        }
        resource "aws_autoscaling_group" "mixed" {
          desired_capacity = 2
          min_size         = 1
          max_size         = 4
          mixed_instances_policy {
            launch_template {
              launch_template_specification {
                launch_template_id = aws_launch_template.web.id
              }
            }
          }
        }
        resource "aws_vpc_endpoint" "ecr" {
          vpc_endpoint_type = "Interface"
          service_name      = "com.amazonaws.example.ecr.api"
          subnet_ids        = [var.a, var.b, var.c]
        }
        resource "aws_vpn_connection" "site" {
          customer_gateway_id = "cgw-123"
          vpn_gateway_id      = "vgw-123"
          type                = "ipsec.1"
        }
        resource "aws_ec2_transit_gateway_vpc_attachment" "app" {
          transit_gateway_id = "tgw-123"
          vpc_id             = "vpc-123"
          subnet_ids         = ["subnet-a", "subnet-b"]
        }
    """, region)
    expected = {
        # count = 3 is one row priced for three keys.
        "aws_kms_key.keys": rate(region, "kms_key_month") * 3,
        "aws_secretsmanager_secret.db": rate(region, "secretsmanager_secret_month"),
        "aws_cloudwatch_metric_alarm.cpu": rate(region, "cloudwatch_alarm_standard_month"),
        "aws_cloudwatch_metric_alarm.fast": rate(region, "cloudwatch_alarm_high_resolution_month"),
        "aws_cloudwatch_composite_alarm.rollup": rate(region, "cloudwatch_alarm_composite_month"),
        "aws_cloudwatch_dashboard.ops": rate(region, "cloudwatch_dashboard_month"),
        "aws_route53_zone.primary": rate(region, "route53_hosted_zone_month"),
        "aws_route53_health_check.calc": rate(region, "route53_health_check_aws_month"),
        "aws_route53_health_check.cw": rate(region, "route53_health_check_aws_month"),
        "aws_route53profiles_profile.dns": rate(region, "route53_profile_hours") * 730,
        "aws_wafv2_web_acl.regional": rate(region, "wafv2_web_acl_month"),
        "aws_wafv2_web_acl.cloudfront": rate(region, "wafv2_web_acl_global_month"),
        "aws_dynamodb_table.provisioned": (
            rate(region, "dynamodb_provisioned_rcu_hours") * 20
            + rate(region, "dynamodb_provisioned_wcu_hours") * 10
        ) * 730,
        "aws_elasticache_cluster.cache": Decimal(str(
            PublicCatalogPricing(region=region, offline=True)
            .elasticache_on_demand_hourly_quote("cache.t3.micro", "redis", region).amount
        )) * 730 * 2,
        "aws_mq_broker.rabbit": Decimal(str(
            PublicCatalogPricing(region=region, offline=True)
            .mq_broker_hourly_quote("mq.m5.large", "RabbitMQ", "SINGLE_INSTANCE", region).amount
        )) * 730,
        "aws_autoscaling_group.web": Decimal(str(
            PublicCatalogPricing(region=region, offline=True)
            .on_demand_hourly_quote("m5.large", region).amount
        )) * 730 * 3,
        # One network interface per subnet; the subnet IDs themselves need not be resolved.
        "aws_vpc_endpoint.ecr": rate(region, "vpc_interface_endpoint_hours") * 730 * 3,
        "aws_vpn_connection.site": rate(region, "vpn_connection_hours") * 730,
        "aws_ec2_transit_gateway_vpc_attachment.app": (
            rate(region, "transit_gateway_vpc_attachment_hours") * 730
        ),
    }
    for address, amount in expected.items():
        row = rows[address]
        assert row["status"] == "partial", (address, row["reason"])
        assert row["monthly_usd"] == round(float(amount), 2), address
        assert row["excluded_components"], address
    assert rows["aws_kms_key.keys"]["catalog_pricing"]["quantity"] == 3
    for address in (
        "aws_route53_health_check.http_unknown", "aws_wafv2_web_acl.unknown_scope",
        "aws_dynamodb_table.on_demand", "aws_dynamodb_table.with_gsi",
        "aws_elasticache_cluster.member", "aws_mq_broker.crdr", "aws_autoscaling_group.mixed",
    ):
        assert rows[address]["status"] == "unknown" and rows[address]["monthly_usd"] is None, address


def test_fixed_fee_models_match_independent_evidence():
    # The bundled catalog and the independent offer-file evidence agree for every bundled region.
    pairs = {
        "kms_key": "kms_key_month",
        "secretsmanager_secret": "secretsmanager_secret_month",
        "cloudwatch_alarm_standard": "cloudwatch_alarm_standard_month",
        "cloudwatch_alarm_high_resolution": "cloudwatch_alarm_high_resolution_month",
        "cloudwatch_dashboard": "cloudwatch_dashboard_month",
        "route53_health_check_aws": "route53_health_check_aws_month",
        "route53_profile": "route53_profile_hours",
        "wafv2_web_acl": "wafv2_web_acl_month",
        "wafv2_web_acl_global": "wafv2_web_acl_global_month",
        "dynamodb_provisioned_rcu": "dynamodb_provisioned_rcu_hours",
        "dynamodb_provisioned_wcu": "dynamodb_provisioned_wcu_hours",
        "cloudwatch_alarm_composite": "cloudwatch_alarm_composite_month",
        "route53_hosted_zone": "route53_hosted_zone_month",
        "vpc_interface_endpoint": "vpc_interface_endpoint_hours",
        "vpn_connection": "vpn_connection_hours",
        "transit_gateway_vpc_attachment": "transit_gateway_vpc_attachment_hours",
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
        resource "aws_vpn_connection" "concentrator" {
          customer_gateway_id = "cgw-123"
          vpn_concentrator_id = "vpn-concentrator-123"
          type                = "ipsec.1"
        }
        resource "aws_vpn_connection" "unsupported_type" {
          customer_gateway_id = "cgw-123"
          vpn_gateway_id      = "vgw-123"
          type                = var.connection_type
        }
    """, "eu-central-1")
    for address in (
        "aws_secretsmanager_secret.replicated", "aws_secretsmanager_secret.partner",
        "aws_cloudwatch_metric_alarm.math", "aws_cloudwatch_metric_alarm.anomaly",
        "aws_cloudwatch_metric_alarm.dynamic_period", "aws_cloudwatch_metric_alarm.odd_period",
        "aws_vpn_connection.concentrator", "aws_vpn_connection.unsupported_type",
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


# ------------------------------------------------------------------ plan path

PLAN_REGION = "eu-central-1"


def plan_change(resource_type, name, actions, before, after, **flags):
    change = {"actions": actions, "before": before, "after": after, **flags}
    return {"address": f"{resource_type}.{name}", "mode": "managed", "type": resource_type, "change": change}


def plan_findings(tmp_path, changes):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"format_version": "1.2", "resource_changes": changes}))
    findings = TerraformPlanScanner(region=PLAN_REGION).scan([path])
    enrich_findings(findings, PublicCatalogPricing(region=PLAN_REGION, offline=True))
    return {f.resource_name: f for f in findings if f.category == Category.COST_CHANGE}, findings


def test_plan_prices_fixed_fee_resources_through_their_lifecycle(tmp_path):
    kms, secret = {"enable_key_rotation": True}, {"name": "db", "replica": [], "type": None}
    alarm = {"metric_name": "CPUUtilization", "period": 300, "metric_query": [], "threshold_metric_id": None}
    fast = {**alarm, "period": 10}
    interface = {"vpc_endpoint_type": "Interface", "subnet_ids": ["subnet-a", "subnet-b"]}
    vpn = {"type": "ipsec.1", "customer_gateway_id": "cgw-123", "vpn_gateway_id": "vgw-123"}
    attachment = {"transit_gateway_id": "tgw-123", "vpc_id": "vpc-123", "subnet_ids": ["subnet-a"]}
    by_name, findings = plan_findings(tmp_path, [
        plan_change("aws_kms_key", "k", ["create"], None, kms),
        plan_change("aws_secretsmanager_secret", "s", ["delete"], secret, None),
        plan_change("aws_cloudwatch_metric_alarm", "a", ["update"], alarm, fast),
        plan_change("aws_vpc_endpoint", "e", ["create"], None, interface),
        plan_change("aws_vpc_endpoint", "grow", ["update"], interface,
                    {**interface, "subnet_ids": ["subnet-a", "subnet-b", "subnet-c"]}),
        plan_change("aws_vpn_connection", "site", ["create"], None, vpn),
        plan_change("aws_ec2_transit_gateway_vpc_attachment", "app", ["create"], None, attachment),
        plan_change("aws_cloudwatch_composite_alarm", "rollup", ["create"], None, {"alarm_name": "rollup"}),
        plan_change("aws_cloudwatch_dashboard", "ops", ["create"], None, {"dashboard_name": "ops"}),
        plan_change("aws_route53_zone", "primary", ["create"], None, {"name": "example.com"}),
        plan_change("aws_route53_health_check", "calc", ["create"], None, {"type": "CALCULATED"}),
        plan_change("aws_route53profiles_profile", "dns", ["create"], None, {"name": "dns-profile"}),
        plan_change("aws_wafv2_web_acl", "regional", ["create"], None, {"name": "r", "scope": "REGIONAL"}),
        plan_change("aws_wafv2_web_acl", "cf", ["create"], None, {"name": "c", "scope": "CLOUDFRONT"}),
        plan_change("aws_dynamodb_table", "orders", ["create"], None, {
            "name": "orders", "billing_mode": "PROVISIONED", "table_class": "STANDARD",
            "read_capacity": 20, "write_capacity": 10, "replica": [], "global_secondary_index": [],
        }),
        plan_change("aws_elasticache_cluster", "cache", ["create"], None, {
            "cluster_id": "cache", "engine": "redis", "node_type": "cache.t3.micro", "num_cache_nodes": 2,
            "replication_group_id": None, "preferred_outpost_arn": None, "outpost_mode": None, "availability_zone": None,
        }),
        plan_change("aws_mq_broker", "rabbit", ["create"], None, {
            "broker_name": "rabbit", "engine_type": "RabbitMQ", "host_instance_type": "mq.m5.large",
            "deployment_mode": "SINGLE_INSTANCE", "data_replication_mode": "NONE",
        }),
    ])
    hours = float(rate(PLAN_REGION, "vpc_interface_endpoint_hours"))
    assert by_name["aws_kms_key.k"].optimized_monthly_cost == round(float(rate(PLAN_REGION, "kms_key_month")), 2)
    assert by_name["aws_secretsmanager_secret.s"].current_monthly_cost == round(
        float(rate(PLAN_REGION, "secretsmanager_secret_month")), 2)
    assert by_name["aws_secretsmanager_secret.s"].optimized_monthly_cost == 0.0
    alarm_finding = by_name["aws_cloudwatch_metric_alarm.a"]
    assert alarm_finding.current_monthly_cost == round(float(rate(PLAN_REGION, "cloudwatch_alarm_standard_month")), 2)
    assert alarm_finding.optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "cloudwatch_alarm_high_resolution_month")), 2)
    assert by_name["aws_vpc_endpoint.e"].optimized_monthly_cost == round(hours * 730 * 2, 2)
    grow = by_name["aws_vpc_endpoint.grow"]
    assert (grow.current_monthly_cost, grow.optimized_monthly_cost) == (round(hours * 730 * 2, 2), round(hours * 730 * 3, 2))
    # Quote metadata and excluded components are recorded, and nothing is reported as unknown.
    assert by_name["aws_kms_key.k"].meta["catalog_pricing"]["after"]["sku"]
    assert by_name["aws_kms_key.k"].meta["excluded_components"]
    assert by_name["aws_vpn_connection.site"].optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "vpn_connection_hours") * 730), 2)
    assert by_name["aws_vpn_connection.site"].meta["excluded_components"]
    assert by_name["aws_ec2_transit_gateway_vpc_attachment.app"].optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "transit_gateway_vpc_attachment_hours") * 730), 2)
    assert by_name["aws_cloudwatch_composite_alarm.rollup"].optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "cloudwatch_alarm_composite_month")), 2)
    assert by_name["aws_cloudwatch_dashboard.ops"].optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "cloudwatch_dashboard_month")), 2)
    assert by_name["aws_route53_zone.primary"].optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "route53_hosted_zone_month")), 2)
    assert by_name["aws_route53_health_check.calc"].optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "route53_health_check_aws_month")), 2)
    assert by_name["aws_route53profiles_profile.dns"].optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "route53_profile_hours") * 730), 2)
    assert by_name["aws_wafv2_web_acl.regional"].optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "wafv2_web_acl_month")), 2)
    assert by_name["aws_wafv2_web_acl.cf"].optimized_monthly_cost == round(
        float(rate(PLAN_REGION, "wafv2_web_acl_global_month")), 2)
    assert by_name["aws_dynamodb_table.orders"].optimized_monthly_cost == round(
        float((
            rate(PLAN_REGION, "dynamodb_provisioned_rcu_hours") * 20
            + rate(PLAN_REGION, "dynamodb_provisioned_wcu_hours") * 10
        ) * 730), 2)
    plan_pricing = PublicCatalogPricing(region=PLAN_REGION, offline=True)
    assert by_name["aws_elasticache_cluster.cache"].optimized_monthly_cost == round(
        plan_pricing.elasticache_on_demand_hourly_quote("cache.t3.micro", "redis", PLAN_REGION).amount * 730 * 2, 2,
    )
    assert by_name["aws_mq_broker.rabbit"].optimized_monthly_cost == round(
        plan_pricing.mq_broker_hourly_quote("mq.m5.large", "RabbitMQ", "SINGLE_INSTANCE", PLAN_REGION).amount * 730, 2,
    )
    assert plan_completeness(findings)["counts"]["unknown"] == 0


def test_plan_ignores_changes_that_do_not_move_the_price(tmp_path):
    interface = {"vpc_endpoint_type": "Interface", "subnet_ids": ["subnet-a"]}
    attachment = {"transit_gateway_id": "tgw-123", "vpc_id": "vpc-123", "subnet_ids": ["subnet-a"]}
    by_name, _ = plan_findings(tmp_path, [
        plan_change("aws_kms_key", "k", ["update"], {"description": "a"}, {"description": "b"}),
        plan_change("aws_vpc_endpoint", "swap", ["update"], interface, {**interface, "subnet_ids": ["subnet-b"]}),
        plan_change("aws_ec2_transit_gateway_vpc_attachment", "swap", ["update"], attachment,
                    {**attachment, "subnet_ids": ["subnet-b"]}),
    ])
    assert by_name == {}


def test_plan_unmodeled_unknown_and_sensitive_inputs_stay_unknown(tmp_path):
    interface = {"vpc_endpoint_type": "Interface", "subnet_ids": ["subnet-a"]}
    alarm = {"metric_name": "CPUUtilization", "period": 60, "metric_query": []}
    by_name, findings = plan_findings(tmp_path, [
        plan_change("aws_secretsmanager_secret", "replica", ["create"], None,
                    {"name": "x", "replica": [{"region": "us-west-2"}], "type": None}),
        plan_change("aws_cloudwatch_metric_alarm", "math", ["create"], None,
                    {"metric_name": None, "period": None, "metric_query": [{"id": "e1"}]}),
        plan_change("aws_cloudwatch_metric_alarm", "unknown_period", ["create"], None,
                    {**alarm, "period": None}, after_unknown={"period": True}),
        plan_change("aws_vpc_endpoint", "unknown_subnets", ["create"], None,
                    {"vpc_endpoint_type": "Interface", "subnet_ids": None}, after_unknown={"subnet_ids": True}),
        plan_change("aws_vpc_endpoint", "partial_subnets", ["create"], None,
                    {"vpc_endpoint_type": "Interface", "subnet_ids": ["subnet-a"]},
                    after_unknown={"subnet_ids": [True]}),
        plan_change("aws_vpc_endpoint", "sensitive_type", ["create"], None,
                    {"vpc_endpoint_type": "Gateway", "subnet_ids": None}, after_sensitive={"vpc_endpoint_type": True}),
        plan_change("aws_vpc_endpoint", "lattice", ["create"], None,
                    {**interface, "resource_configuration_arn": "arn:aws:vpc-lattice:x"}),
        plan_change("aws_vpc_endpoint", "gwlb", ["create"], None,
                    {"vpc_endpoint_type": "GatewayLoadBalancer", "subnet_ids": ["subnet-a"]}),
        plan_change("aws_vpn_connection", "concentrator", ["create"], None,
                    {"type": "ipsec.1", "vpn_concentrator_id": "vpn-concentrator-123"}),
        plan_change("aws_vpn_connection", "high_bandwidth", ["create"], None,
                    {"type": "ipsec.1", "tunnel_bandwidth": "5Gbps"}),
    ])
    for name in (
        "aws_secretsmanager_secret.replica", "aws_cloudwatch_metric_alarm.math",
        "aws_cloudwatch_metric_alarm.unknown_period", "aws_vpc_endpoint.unknown_subnets",
        "aws_vpc_endpoint.partial_subnets", "aws_vpc_endpoint.sensitive_type",
        "aws_vpc_endpoint.lattice", "aws_vpc_endpoint.gwlb",
        "aws_vpn_connection.concentrator", "aws_vpn_connection.high_bandwidth",
    ):
        assert by_name[name].optimized_monthly_cost is None, name
        assert by_name[name].meta.get("pricing_support") != "no-direct-charge", name
    assert plan_completeness(findings)["counts"]["unknown"] == 10


def test_plan_gateway_endpoint_has_no_direct_charge_and_mixed_changes_stay_unknown(tmp_path):
    gateway = {"vpc_endpoint_type": "Gateway", "subnet_ids": None}
    interface = {"vpc_endpoint_type": "Interface", "subnet_ids": ["subnet-a"]}
    by_name, findings = plan_findings(tmp_path, [
        plan_change("aws_vpc_endpoint", "s3", ["create"], None, gateway),
        plan_change("aws_vpc_endpoint", "gone", ["delete"], gateway, None),
        plan_change("aws_vpc_endpoint", "switch", ["update"], gateway, interface),
    ])
    assert by_name["aws_vpc_endpoint.s3"].meta["pricing_support"] == "no-direct-charge"
    assert by_name["aws_vpc_endpoint.gone"].meta["pricing_support"] == "no-direct-charge"
    switch = by_name["aws_vpc_endpoint.switch"]
    assert switch.meta.get("pricing_support") != "no-direct-charge"
    assert (switch.current_monthly_cost, switch.optimized_monthly_cost) == (None, round(
        float(rate(PLAN_REGION, "vpc_interface_endpoint_hours")) * 730, 2))
    counts = plan_completeness(findings)["counts"]
    assert counts["no_direct_charge"] == 2 and counts["unknown"] == 1


def test_vpn_connection_sensitive_values_never_escape_findings(tmp_path):
    secret = "synthetic-vpn-preshared-key"
    _, findings = plan_findings(tmp_path, [
        plan_change(
            "aws_vpn_connection", "site", ["create"], None,
            {"type": "ipsec.1", "customer_gateway_id": "cgw-123", "tunnel1_preshared_key": secret},
            after_sensitive={"tunnel1_preshared_key": True},
        ),
    ])
    finding = next(f for f in findings if f.resource_type == "aws_vpn_connection")
    assert finding.optimized_monthly_cost is not None
    assert secret not in repr(finding)

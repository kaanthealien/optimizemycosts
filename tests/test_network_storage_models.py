"""Lifecycle, unknown-path and evidence tests for the NAT Gateway, EIP and EBS models.

Expected prices come from price-evidence.json, which is derived from raw AWS offer files by
scripts/verify_price_evidence.py and not from the bundled catalog or the project's selectors.
"""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from optimizemycosts.enrich import enrich_findings
from optimizemycosts.models import Category
from optimizemycosts.pricing.aws import CatalogPrice, PublicCatalogPricing
from optimizemycosts.scanner.static_cost import estimate_root_module
from optimizemycosts.scanner.terraform import TerraformPlanScanner

EVIDENCE = json.loads(
    (Path(__file__).resolve().parents[1] / "src/optimizemycosts/data/price-evidence.json").read_text()
)
REGION = "us-east-1"


def rate(region: str, name: str) -> dict:
    for offer in EVIDENCE["regions"][region]:
        if name in offer["components"]:
            return offer["components"][name]["candidates"][0]
    raise KeyError(name)


def monthly(region: str, name: str, quantity: float) -> float:
    return round(float(Decimal(rate(region, name)["usd"]) * Decimal(str(quantity))), 2)


class EvidencePricing(PublicCatalogPricing):
    """Serves the independently derived reference rates through the normal pricing interface."""

    def _quote(self, region, name, unit):
        entry = rate(region or self.region, name)
        return CatalogPrice(
            float(entry["usd"]), "USD", unit, entry["effective_date"], entry["description"] or "",
            entry["sku"], source="independent AWS offer file", catalog_publication_date="2026-12-01T00:00:00Z",
        )

    def nat_gateway_hourly_quote(self, region=None):
        return self._quote(region, "nat_gateway_hours", "Hrs")

    def ebs_storage_quote(self, volume_type, region=None):
        if volume_type not in ("gp2", "gp3"):
            return None
        return self._quote(region, f"ebs_{volume_type}_storage", "GB-Mo")

    def public_ipv4_hourly_quote(self, region=None):
        return self._quote(region, "public_ipv4_in_use", "Hrs")

    def fixed_fee_quote(self, kind, region=None):
        names = {
            "kms_key": ("kms_key_month", "Keys"),
            "secretsmanager_secret": ("secretsmanager_secret_month", "Secrets"),
            "cloudwatch_alarm_standard": ("cloudwatch_alarm_standard_month", "Alarms"),
            "cloudwatch_alarm_high_resolution": ("cloudwatch_alarm_high_resolution_month", "Alarms"),
            "cloudwatch_alarm_composite": ("cloudwatch_alarm_composite_month", "Alarms"),
            "cloudwatch_dashboard": ("cloudwatch_dashboard_month", "Dashboards"),
            "route53_hosted_zone": ("route53_hosted_zone_month", "HostedZone"),
            "route53_health_check_aws": ("route53_health_check_aws_month", "Mo"),
            "route53_profile": ("route53_profile_hours", "Hrs"),
            "wafv2_web_acl": ("wafv2_web_acl_month", "Month"),
            "wafv2_web_acl_global": ("wafv2_web_acl_global_month", "Month"),
            "dynamodb_provisioned_rcu": ("dynamodb_provisioned_rcu_hours", "ReadCapacityUnit-Hrs"),
            "dynamodb_provisioned_wcu": ("dynamodb_provisioned_wcu_hours", "WriteCapacityUnit-Hrs"),
            "vpc_interface_endpoint": ("vpc_interface_endpoint_hours", "Hrs"),
            "vpn_connection": ("vpn_connection_hours", "Hrs"),
            "transit_gateway_vpc_attachment": ("transit_gateway_vpc_attachment_hours", "hour"),
        }
        if kind not in names:
            return None
        name, unit = names[kind]
        return self._quote(region, name, unit)

    def load_balancer_hourly_quote(self, load_balancer_type, region=None):
        name = {"application": "alb_hours", "network": "nlb_hours"}.get(load_balancer_type)
        return self._quote(region, name, "Hrs") if name else None


def pricing(region: str = REGION) -> EvidencePricing:
    return EvidencePricing(region=region, offline=True)


def change(resource_type, address, actions, before, after, **extra):
    change_data = {"actions": actions, "before": before, "after": after, **extra}
    return {"address": address, "mode": "managed", "type": resource_type, "change": change_data}


def configuration(*resources):
    """resources: (address, expressions) pairs."""
    return {"root_module": {"resources": [
        {"address": address, "type": address.split(".")[-2] if "." in address else address,
         "expressions": expressions}
        for address, expressions in resources
    ]}}


def plan_prices(tmp_path, changes, config=None, region=REGION):
    payload = {"format_version": "1.2", "resource_changes": changes}
    if config is not None:
        payload["configuration"] = config
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(payload))
    findings = TerraformPlanScanner(region=region).scan([path])
    enrich_findings(findings, pricing(region))
    return {
        f.resource_name: (f.current_monthly_cost, f.optimized_monthly_cost)
        for f in findings if f.category == Category.COST_CHANGE
    }, findings


def cost_change(findings, name):
    return next(
        f for f in findings
        if f.resource_name == name and f.category == Category.COST_CHANGE and f.meta.get("plan_change")
    )


def static_rows(tmp_path, source, region=REGION):
    (tmp_path / "main.tf").write_text(f'provider "aws" {{\n  region = "{region}"\n}}\n{source}')
    result = estimate_root_module(tmp_path, pricing(region))
    return {row["address"]: row for row in result["resources"]}


# ---------------------------------------------------------------- NAT gateway

def test_nat_lifecycle_prices_only_the_zonal_hourly_component(tmp_path):
    expected = monthly(REGION, "nat_gateway_hours", 730)
    assert expected == 32.85  # also the AWS pricing page example rate of $0.045 per hour
    values = {"connectivity_type": "public", "availability_mode": "zonal"}
    prices, findings = plan_prices(tmp_path, [
        change("aws_nat_gateway", "aws_nat_gateway.create", ["create"], None, values),
        change("aws_nat_gateway", "aws_nat_gateway.delete", ["delete"], values, None),
        change("aws_nat_gateway", "aws_nat_gateway.replace", ["delete", "create"], values, values),
        change("aws_nat_gateway", "aws_nat_gateway.noop", ["no-op"], values, values),
    ])
    assert prices["aws_nat_gateway.create"] == (0.0, expected)
    assert prices["aws_nat_gateway.delete"] == (expected, 0.0)
    assert "aws_nat_gateway.noop" not in prices
    created = cost_change(findings, "aws_nat_gateway.create")
    quote = created.meta["catalog_pricing"]["after"]
    assert quote["sku"] == rate(REGION, "nat_gateway_hours")["sku"] and quote["quantity"] == 730
    excluded = created.meta["excluded_components"]
    assert {"data_processing_per_gb", "data_transfer"} <= {item["name"] for item in excluded}


@pytest.mark.parametrize("after, flags", [
    ({"connectivity_type": "public", "availability_mode": "regional"}, {}),
    ({"connectivity_type": "private", "availability_mode": "zonal"}, {}),
    ({"connectivity_type": None, "availability_mode": "zonal"}, {"after_unknown": {"connectivity_type": True}}),
    ({"connectivity_type": "public", "availability_mode": None}, {"after_sensitive": {"availability_mode": True}}),
])
def test_nat_unknown_and_unsupported_modes_are_never_priced(tmp_path, after, flags):
    prices, _ = plan_prices(tmp_path, [change("aws_nat_gateway", "aws_nat_gateway.x", ["create"], None, after, **flags)])
    assert prices["aws_nat_gateway.x"] == (0.0, None)


def test_nat_provider_defaults_apply_only_when_the_configuration_omits_the_arguments(tmp_path):
    expected = monthly(REGION, "nat_gateway_hours", 730)
    unset = {"connectivity_type": "public", "availability_mode": None, "subnet_id": None}
    flags = {"after_unknown": {"availability_mode": True, "subnet_id": True}}
    omitted = configuration(("aws_nat_gateway.n", {"subnet_id": {"references": ["aws_subnet.a.id"]}}))
    prices, _ = plan_prices(tmp_path, [change("aws_nat_gateway", "aws_nat_gateway.n[0]", ["create"], None,
                                              unset, **flags)], omitted)
    assert prices["aws_nat_gateway.n[0]"][1] == expected
    cases = {
        "mode is configured by a variable": configuration(
            ("aws_nat_gateway.n", {"availability_mode": {"references": ["var.mode"]}})),
        "regional-only argument is set": configuration(
            ("aws_nat_gateway.n", {"vpc_id": {"references": ["aws_vpc.a.id"]}})),
        "regional address blocks are set": configuration(
            ("aws_nat_gateway.n", {"availability_zone_address": [{"allocation_ids": {"references": ["x"]}}]})),
        "no configuration record": None,
    }
    for label, config in cases.items():
        prices, _ = plan_prices(tmp_path, [change("aws_nat_gateway", "aws_nat_gateway.n[0]", ["create"], None,
                                                  unset, **flags)], config)
        assert prices["aws_nat_gateway.n[0]"][1] is None, label


def test_nat_resource_region_override_selects_that_regions_price(tmp_path):
    values = {"connectivity_type": "public", "availability_mode": "zonal", "region": "eu-west-1"}
    prices, _ = plan_prices(tmp_path, [change("aws_nat_gateway", "aws_nat_gateway.eu", ["create"], None, values)])
    assert prices["aws_nat_gateway.eu"][1] == monthly("eu-west-1", "nat_gateway_hours", 730)
    assert prices["aws_nat_gateway.eu"][1] != monthly(REGION, "nat_gateway_hours", 730)
    unknown = {**values, "region": None}
    prices, _ = plan_prices(
        tmp_path, [change("aws_nat_gateway", "aws_nat_gateway.u", ["create"], None, unknown,
                          after_unknown={"region": True})],
        configuration(("aws_nat_gateway.u", {"region": {"references": ["var.region"]}})),
    )
    assert prices["aws_nat_gateway.u"][1] is None


def test_nat_static_count_and_region(tmp_path):
    rows = static_rows(tmp_path, '''
resource "aws_nat_gateway" "pair" { count = 2 }
resource "aws_nat_gateway" "off" { count = 0 }
resource "aws_nat_gateway" "regional" { availability_mode = "regional" }
resource "aws_nat_gateway" "dynamic" { for_each = toset(["a"]) }
''', region="eu-central-1")
    pair = rows["aws_nat_gateway.pair"]
    assert pair["status"] == "partial"
    assert pair["monthly_usd"] == monthly("eu-central-1", "nat_gateway_hours", 1460)
    assert pair["catalog_pricing"]["sku"] == rate("eu-central-1", "nat_gateway_hours")["sku"]
    assert {c["name"] for c in pair["excluded_components"]} >= {"data_processing_per_gb"}
    assert rows["aws_nat_gateway.off"]["status"] == "not-created"
    assert rows["aws_nat_gateway.regional"]["monthly_usd"] is None
    assert rows['aws_nat_gateway.dynamic["a"]']["status"] == "partial"
    assert rows['aws_nat_gateway.dynamic["a"]']["monthly_usd"] == monthly(
        "eu-central-1", "nat_gateway_hours", 730,
    )


# ------------------------------------------------------------------------- EIP

AMAZON = {"domain": "vpc", "public_ipv4_pool": "amazon", "customer_owned_ipv4_pool": None}


def test_eip_lifecycle_uses_one_rate_for_in_use_and_idle(tmp_path):
    expected = monthly(REGION, "public_ipv4_in_use", 730)
    assert expected == 3.65
    assert rate(REGION, "public_ipv4_in_use")["usd"] == rate(REGION, "public_ipv4_idle")["usd"]
    prices, _ = plan_prices(tmp_path, [
        change("aws_eip", "aws_eip.create", ["create"], None, AMAZON),
        change("aws_eip", "aws_eip.delete", ["delete"], AMAZON, None),
        change("aws_eip", "aws_eip.replace", ["delete", "create"], AMAZON, AMAZON),
    ])
    assert prices["aws_eip.create"] == (0.0, expected)
    assert prices["aws_eip.delete"] == (expected, 0.0)
    # Replacing an address with identical priced attributes does not change the price.
    assert "aws_eip.replace" not in prices
    coip = {**AMAZON, "public_ipv4_pool": None, "customer_owned_ipv4_pool": "ipv4pool-coip-1"}
    prices, _ = plan_prices(tmp_path, [change("aws_eip", "aws_eip.coip", ["create"], None, coip)])
    assert prices["aws_eip.coip"] == (0.0, 0.0)


def test_eip_default_pool_requires_proof_it_was_not_configured(tmp_path):
    expected = monthly(REGION, "public_ipv4_in_use", 730)
    unset = {"domain": "vpc", "public_ipv4_pool": None, "customer_owned_ipv4_pool": None}
    config = configuration(("aws_eip.a", {"domain": {"constant_value": "vpc"}}))
    # An indexed plan address resolves to its configuration record and the default applies.
    prices, _ = plan_prices(tmp_path, [change("aws_eip", "aws_eip.a[0]", ["create"], None, unset)], config)
    assert prices["aws_eip.a[0]"][1] == expected
    # A variable-driven pool that is unknown at plan time must not be priced as an Amazon address.
    variable = configuration(("aws_eip.a", {"public_ipv4_pool": {"references": ["var.pool"]}}))
    prices, _ = plan_prices(tmp_path, [change("aws_eip", "aws_eip.a[0]", ["create"], None, unset)], variable)
    assert prices["aws_eip.a[0]"][1] is None
    # No configuration record at all: omission cannot be proven, so the price stays unknown.
    prices, _ = plan_prices(tmp_path, [change("aws_eip", "aws_eip.a[0]", ["create"], None, unset)])
    assert prices["aws_eip.a[0]"][1] is None
    # Unknown or sensitive configured pool values stay unknown.
    prices, _ = plan_prices(
        tmp_path, [change("aws_eip", "aws_eip.a[1]", ["create"], None, {**AMAZON, "public_ipv4_pool": None},
                          after_unknown={"public_ipv4_pool": True})],
        configuration(("aws_eip.a", {"public_ipv4_pool": {"references": ["var.pool"]}})),
    )
    assert prices["aws_eip.a[1]"][1] is None


@pytest.mark.parametrize("extra, flags, expression", [
    ({"address": "203.0.113.7"}, {}, "address"),
    ({"ipam_pool_id": "ipam-pool-1"}, {}, "ipam_pool_id"),
    ({"network_border_group": "us-east-1-lax-1"}, {}, "network_border_group"),
    ({"domain": "standard"}, {}, "domain"),
    ({"ipam_pool_id": None}, {"after_unknown": {"ipam_pool_id": True}}, "ipam_pool_id"),
])
def test_eip_unmodeled_address_sources_are_unknown(tmp_path, extra, flags, expression):
    config = configuration(("aws_eip.x", {expression: {"constant_value": "set"}}))
    prices, _ = plan_prices(
        tmp_path, [change("aws_eip", "aws_eip.x", ["create"], None, {**AMAZON, **extra}, **flags)], config
    )
    assert prices["aws_eip.x"][1] is None
    # An unset computed attribute is also unknown in a real plan and must not block pricing.
    plain = configuration(("aws_eip.y", {"domain": {"constant_value": "vpc"}}))
    prices, _ = plan_prices(
        tmp_path, [change("aws_eip", "aws_eip.y", ["create"], None, {**AMAZON, "ipam_pool_id": None},
                          after_unknown={"ipam_pool_id": True})], plain
    )
    assert prices["aws_eip.y"][1] == monthly(REGION, "public_ipv4_in_use", 730)


def test_eip_blocker_change_alone_is_reported(tmp_path):
    config = configuration(("aws_eip.x", {"domain": {"constant_value": "vpc"}}))
    prices, _ = plan_prices(
        tmp_path, [change("aws_eip", "aws_eip.x", ["update"], AMAZON, {**AMAZON, "address": "203.0.113.7"})], config
    )
    assert prices["aws_eip.x"] == (monthly(REGION, "public_ipv4_in_use", 730), None)


def test_eip_static_estimate(tmp_path):
    rows = static_rows(tmp_path, '''
resource "aws_eip" "plain" {}
resource "aws_eip" "pair" { count = 2 }
resource "aws_eip" "pool" { public_ipv4_pool = var.pool }
resource "aws_eip" "byoip" { address = "203.0.113.7" }
resource "aws_eip" "ipam" { ipam_pool_id = "ipam-pool-1" }
resource "aws_eip" "custom" { public_ipv4_pool = "ipv4pool-ec2-1" }
resource "aws_eip" "coip" { customer_owned_ipv4_pool = "ipv4pool-coip-1" }
''', region="eu-west-1")
    assert rows["aws_eip.plain"]["monthly_usd"] == monthly("eu-west-1", "public_ipv4_in_use", 730)
    assert rows["aws_eip.plain"]["catalog_pricing"]["sku"] == rate("eu-west-1", "public_ipv4_in_use")["sku"]
    assert rows["aws_eip.pair"]["monthly_usd"] == monthly("eu-west-1", "public_ipv4_in_use", 1460)
    for name in ("pool", "byoip", "ipam", "custom"):
        assert rows[f"aws_eip.{name}"]["monthly_usd"] is None, name
    coip = rows["aws_eip.coip"]
    assert coip["status"] == "no-direct-charge" and coip["monthly_usd"] == 0.0
    assert coip["documentation_url"].startswith("https://aws.amazon.com/vpc/")


# ------------------------------------------------------------------------- EBS

def ebs(**values):
    return {"availability_zone": "us-east-1a", "type": "gp2", "size": 100, **values}


def test_ebs_lifecycle_prices_gp2_and_gp3_baseline_storage(tmp_path):
    gp2 = monthly(REGION, "ebs_gp2_storage", 100)
    assert gp2 == 10.0  # AWS EBS pricing page example: $0.10 per GB-month
    gp3_rate = Decimal(rate(REGION, "ebs_gp3_storage")["usd"])
    assert gp3_rate == Decimal("0.08")  # AWS EBS pricing page example for gp3
    prices, findings = plan_prices(tmp_path, [
        change("aws_ebs_volume", "aws_ebs_volume.create", ["create"], None, ebs()),
        change("aws_ebs_volume", "aws_ebs_volume.grow", ["update"], ebs(), ebs(size=200)),
        change("aws_ebs_volume", "aws_ebs_volume.delete", ["delete"], ebs(), None),
        change("aws_ebs_volume", "aws_ebs_volume.retype", ["update"], ebs(),
               ebs(type="gp3", iops=3000, throughput=125)),
    ])
    assert prices["aws_ebs_volume.create"] == (0.0, gp2)
    assert prices["aws_ebs_volume.grow"] == (gp2, monthly(REGION, "ebs_gp2_storage", 200))
    assert prices["aws_ebs_volume.delete"] == (gp2, 0.0)
    assert prices["aws_ebs_volume.retype"] == (gp2, monthly(REGION, "ebs_gp3_storage", 100))
    excluded = {i["name"] for i in cost_change(findings, "aws_ebs_volume.create").meta["excluded_components"]}
    assert {"snapshots", "fast_snapshot_restore"} <= excluded


def test_ebs_gp3_baseline_default_and_above_baseline_unknown(tmp_path):
    omitted = ebs(type="gp3", iops=None, throughput=None)
    flags = {"after_unknown": {"iops": True, "throughput": True}}
    config = configuration(("aws_ebs_volume.d", {"type": {"constant_value": "gp3"}}))
    prices, _ = plan_prices(tmp_path, [change("aws_ebs_volume", "aws_ebs_volume.d", ["create"], None, omitted, **flags)], config)
    assert prices["aws_ebs_volume.d"][1] == monthly(REGION, "ebs_gp3_storage", 100)
    # Without proof that the arguments were omitted, unknown values are not assumed to be baseline.
    prices, _ = plan_prices(tmp_path, [change("aws_ebs_volume", "aws_ebs_volume.d", ["create"], None, omitted, **flags)])
    assert prices["aws_ebs_volume.d"][1] is None
    configured = configuration(("aws_ebs_volume.d", {"iops": {"references": ["var.iops"]}}))
    prices, _ = plan_prices(tmp_path, [change("aws_ebs_volume", "aws_ebs_volume.d", ["create"], None, omitted, **flags)], configured)
    assert prices["aws_ebs_volume.d"][1] is None
    prices, _ = plan_prices(tmp_path, [change("aws_ebs_volume", "aws_ebs_volume.e", ["create"], None,
                                              ebs(type="gp3", iops=6000, throughput=125))])
    expected_iops = round(monthly(REGION, "ebs_gp3_storage", 100) + float(rate(REGION, "ebs_gp3_extra_iops")["usd"]) * 3000, 2)
    assert prices["aws_ebs_volume.e"][1] == expected_iops
    prices, _ = plan_prices(tmp_path, [change("aws_ebs_volume", "aws_ebs_volume.t", ["create"], None,
                                              ebs(type="gp3", iops=3000, throughput=250))])
    expected_tp = round(monthly(REGION, "ebs_gp3_storage", 100) + float(rate(REGION, "ebs_gp3_extra_throughput")["usd"]) * (125 / 1024), 2)
    assert prices["aws_ebs_volume.t"][1] == expected_tp
    prices, _ = plan_prices(tmp_path, [change("aws_ebs_volume", "aws_ebs_volume.bad", ["create"], None,
                                              ebs(type="gp3", iops=100, throughput=125))])
    assert prices["aws_ebs_volume.bad"][1] is None


@pytest.mark.parametrize("overrides, flags", [
    ({"outpost_arn": "arn:aws:outposts:us-east-1:111111111111:outpost/op-1"}, {}),
    ({"snapshot_id": "snap-1", "volume_initialization_rate": 300}, {}),
    ({"outpost_arn": None}, {"after_unknown": {"outpost_arn": True}}),
    ({"availability_zone": "us-west-2-lax-1a"}, {}),
    ({"type": "io2", "iops": 4000}, {}),
    ({"type": "st1"}, {}),
    ({"type": "GP2"}, {}),
    ({"size": 12.5}, {}),
    ({"size": True}, {}),
    ({"size": 0}, {}),
])
def test_ebs_unmodeled_price_drivers_are_unknown(tmp_path, overrides, flags):
    config = configuration(("aws_ebs_volume.v", {"outpost_arn": {"references": ["var.op"]}}))
    prices, _ = plan_prices(
        tmp_path, [change("aws_ebs_volume", "aws_ebs_volume.v", ["create"], None, ebs(**overrides), **flags)], config
    )
    assert prices["aws_ebs_volume.v"][1] is None


def test_ebs_known_standard_zone_and_unknown_zone_are_priced(tmp_path):
    for zone in ("us-east-1a", None):
        prices, _ = plan_prices(tmp_path, [change("aws_ebs_volume", "aws_ebs_volume.z", ["create"], None,
                                                  ebs(availability_zone=zone))])
        assert prices["aws_ebs_volume.z"][1] == monthly(REGION, "ebs_gp2_storage", 100)


def test_ebs_resource_region_override_and_blocker_change(tmp_path):
    prices, _ = plan_prices(tmp_path, [change("aws_ebs_volume", "aws_ebs_volume.eu", ["create"], None,
                                              ebs(region="eu-west-1", availability_zone="eu-west-1a"))])
    assert prices["aws_ebs_volume.eu"][1] == monthly("eu-west-1", "ebs_gp2_storage", 100)
    prices, _ = plan_prices(tmp_path, [change(
        "aws_ebs_volume", "aws_ebs_volume.o", ["update"], ebs(), ebs(outpost_arn="arn:aws:outposts:::outpost/op-1")
    )])
    assert prices["aws_ebs_volume.o"] == (monthly(REGION, "ebs_gp2_storage", 100), None)


def test_ebs_static_estimate(tmp_path):
    rows = static_rows(tmp_path, '''
resource "aws_ebs_volume" "default_type" { size = 100 }
resource "aws_ebs_volume" "gp3_default" {
  type = "gp3"
  size = 50
  count = 2
}
resource "aws_ebs_volume" "gp3_baseline" {
  type = "gp3"
  size = 50
  iops = 3000
  throughput = 125
}
resource "aws_ebs_volume" "extra" {
  type = "gp3"
  size = 50
  iops = 4000
}
resource "aws_ebs_volume" "outpost" {
  size = 50
  outpost_arn = "arn:aws:outposts:us-east-1:111111111111:outpost/op-1"
}
resource "aws_ebs_volume" "init_rate" {
  snapshot_id = "snap-1"
  size = 50
  volume_initialization_rate = 300
}
resource "aws_ebs_volume" "io" {
  type = "io2"
  size = 50
}
resource "aws_ebs_volume" "dynamic" { size = var.size }
resource "aws_ebs_volume" "local_zone" {
  size = 50
  availability_zone = "us-west-2-lax-1a"
}
''', region="ap-northeast-1")
    assert rows["aws_ebs_volume.default_type"]["monthly_usd"] == monthly("ap-northeast-1", "ebs_gp2_storage", 100)
    assert rows["aws_ebs_volume.gp3_default"]["monthly_usd"] == monthly("ap-northeast-1", "ebs_gp3_storage", 100)
    assert rows["aws_ebs_volume.gp3_baseline"]["monthly_usd"] == monthly("ap-northeast-1", "ebs_gp3_storage", 50)
    assert rows["aws_ebs_volume.gp3_baseline"]["catalog_pricing"]["sku"] == (
        rate("ap-northeast-1", "ebs_gp3_storage")["sku"]
    )
    expected_extra = round(
        monthly("ap-northeast-1", "ebs_gp3_storage", 50)
        + float(rate("ap-northeast-1", "ebs_gp3_extra_iops")["usd"]) * 1000,
        2,
    )
    assert rows["aws_ebs_volume.extra"]["monthly_usd"] == expected_extra
    for name in ("outpost", "init_rate", "io", "dynamic", "local_zone"):
        assert rows[f"aws_ebs_volume.{name}"]["monthly_usd"] is None, name
        assert rows[f"aws_ebs_volume.{name}"]["status"] == "unknown"

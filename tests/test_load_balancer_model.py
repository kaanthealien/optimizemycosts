"""ALB/NLB hourly model: lifecycle, provider defaults, unknown paths and static estimates.

Expected prices come from the independent raw-offer reference in price-evidence.json.
"""

import pytest

from tests.test_network_storage_models import (
    REGION, change, configuration, cost_change, monthly, plan_prices, rate, static_rows,
)

APP = {"load_balancer_type": "application", "internal": False}
NET = {"load_balancer_type": "network", "internal": False}


def alb(region=REGION):
    return monthly(region, "alb_hours", 730)


def test_lb_lifecycle_prices_the_hourly_component_only(tmp_path):
    expected = alb()
    assert expected == 16.43  # $0.0225 per hour in us-east-1
    prices, findings = plan_prices(tmp_path, [
        change("aws_lb", "aws_lb.create", ["create"], None, APP),
        change("aws_lb", "aws_lb.delete", ["delete"], NET, None),
        change("aws_lb", "aws_lb.switch", ["delete", "create"], APP, NET),
        change("aws_lb", "aws_lb.same", ["update"], APP, APP),
    ])
    assert prices["aws_lb.create"] == (0.0, expected)
    assert prices["aws_lb.delete"] == (monthly(REGION, "nlb_hours", 730), 0.0)
    assert prices["aws_lb.switch"] == (expected, monthly(REGION, "nlb_hours", 730))
    # An unchanged price yields only the companion finding that keeps usage charges unknown.
    assert prices["aws_lb.same"] == (None, None)
    assert not any(
        f.meta.get("plan_change") for f in findings if f.resource_name == "aws_lb.same"
    )
    created = cost_change(findings, "aws_lb.create")
    quote = created.meta["catalog_pricing"]["after"]
    assert quote["sku"] == rate(REGION, "alb_hours")["sku"] and quote["quantity"] == 730
    excluded = {item["name"] for item in created.meta["excluded_components"]}
    assert {"lcu_nlcu_capacity_units", "public_ipv4_addresses", "data_transfer"} <= excluded
    # The companion finding keeps the usage-dependent charges visible as unknown.
    assert any(
        f.meta.get("pricing_support") == "usage-based-unpriced" and f.resource_name == "aws_lb.create"
        for f in findings
    )


def test_lb_default_type_requires_proof_it_was_omitted(tmp_path):
    unset = {"load_balancer_type": None, "internal": False}
    flags = {"after_unknown": {"load_balancer_type": True}}
    omitted = configuration(("aws_lb.web", {"internal": {"constant_value": False}}))
    prices, _ = plan_prices(tmp_path, [change("aws_lb", "aws_lb.web[0]", ["create"], None, unset, **flags)], omitted)
    assert prices["aws_lb.web[0]"][1] == alb()
    for label, config in {
        "type set by a variable": configuration(("aws_lb.web", {"load_balancer_type": {"references": ["var.t"]}})),
        "no configuration record": None,
    }.items():
        prices, _ = plan_prices(tmp_path, [change("aws_lb", "aws_lb.web[0]", ["create"], None, unset, **flags)], config)
        assert prices["aws_lb.web[0]"][1] is None, label
    prices, _ = plan_prices(tmp_path, [change("aws_lb", "aws_lb.gw", ["create"], None,
                                              {"load_balancer_type": "gateway"})])
    assert prices["aws_lb.gw"][1] is None


@pytest.mark.parametrize("overrides, flags", [
    ({"minimum_load_balancer_capacity": [{"capacity_units": 100}]}, {}),
    ({"ipam_pools": [{"ipv4_ipam_pool_id": "ipam-pool-1"}]}, {}),
    ({"customer_owned_ipv4_pool": "ipv4pool-coip-1"}, {}),
    ({"minimum_load_balancer_capacity": []}, {"after_unknown": {"minimum_load_balancer_capacity": True}}),
])
def test_lb_unmodeled_price_drivers_are_unknown(tmp_path, overrides, flags):
    config = configuration(("aws_lb.x", {"minimum_load_balancer_capacity": {"references": ["var.c"]},
                                         "ipam_pools": {"references": ["var.p"]}}))
    prices, _ = plan_prices(
        tmp_path, [change("aws_lb", "aws_lb.x", ["create"], None, {**APP, **overrides}, **flags)], config
    )
    assert prices["aws_lb.x"][1] is None


def test_lb_empty_blocks_and_unset_computed_values_do_not_block_pricing(tmp_path):
    empty = {**APP, "minimum_load_balancer_capacity": [], "ipam_pools": [], "customer_owned_ipv4_pool": None}
    config = configuration(("aws_lb.y", {"internal": {"constant_value": False}}))
    prices, _ = plan_prices(tmp_path, [change(
        "aws_lb", "aws_lb.y", ["create"], None, empty,
        after_unknown={"minimum_load_balancer_capacity": [], "ipam_pools": True},
    )], config)
    assert prices["aws_lb.y"][1] == alb()


def test_lb_blocker_change_and_region_override(tmp_path):
    reserved = {**APP, "minimum_load_balancer_capacity": [{"capacity_units": 100}]}
    prices, _ = plan_prices(tmp_path, [change("aws_lb", "aws_lb.r", ["update"], APP, reserved)])
    assert prices["aws_lb.r"] == (alb(), None)
    prices, _ = plan_prices(tmp_path, [change("aws_lb", "aws_lb.eu", ["create"], None, {**NET, "region": "eu-central-1"})])
    assert prices["aws_lb.eu"][1] == monthly("eu-central-1", "nlb_hours", 730)
    assert prices["aws_lb.eu"][1] != monthly(REGION, "nlb_hours", 730)


def test_lb_static_estimate(tmp_path):
    rows = static_rows(tmp_path, '''
resource "aws_lb" "default_type" {}
resource "aws_lb" "network" {
  load_balancer_type = "network"
  count = 2
}
resource "aws_lb" "gateway" { load_balancer_type = "gateway" }
resource "aws_lb" "dynamic" { load_balancer_type = var.type }
resource "aws_lb" "reserved" {
  minimum_load_balancer_capacity {
    capacity_units = 100
  }
}
resource "aws_lb" "ipam" {
  ipam_pools {
    ipv4_ipam_pool_id = "ipam-pool-1"
  }
}
resource "aws_lb" "outposts" { customer_owned_ipv4_pool = "ipv4pool-coip-1" }
''', region="eu-west-1")
    default = rows["aws_lb.default_type"]
    assert default["monthly_usd"] == monthly("eu-west-1", "alb_hours", 730)
    assert default["catalog_pricing"]["sku"] == rate("eu-west-1", "alb_hours")["sku"]
    assert {c["name"] for c in default["excluded_components"]} >= {"lcu_nlcu_capacity_units"}
    assert rows["aws_lb.network"]["monthly_usd"] == monthly("eu-west-1", "nlb_hours", 1460)
    for name in ("gateway", "dynamic", "reserved", "ipam", "outposts"):
        assert rows[f"aws_lb.{name}"]["monthly_usd"] is None, name
        assert rows[f"aws_lb.{name}"]["status"] == "unknown"

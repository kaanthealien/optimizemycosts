"""The shared guard table, the documented provider defaults and the operating-system assumption."""

import json
import re

import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.price_guards import GUARDS, UNKNOWN, guard_attributes, guard_violation, standard_zone, unset
from optimizemycosts.pricing.provider_defaults import DEFAULTS, apply_defaults, default_arguments
from optimizemycosts.scanner.terraform import _PRICE_BLOCKERS, _PRICE_CONTEXT, _PRICED_ARGUMENTS

# ------------------------------------------------------------------------------------- guard table


def test_unset_treats_an_empty_block_as_configured():
    # `instance_market_options {}` parses to [{}] and already selects spot, so it is not "unset".
    assert unset(None) and unset("") and unset([])
    assert not unset([{}]) and not unset({}) and not unset(False) and not unset(0)


@pytest.mark.parametrize("zone, safe", [
    ("us-east-1a", True), ("eu-central-1b", True), ("ap-southeast-2c", True),
    ("us-west-2-lax-1a", False), ("ap-southeast-1-bkk-1a", False), ("us-east-1-wl1-bos-wlz-1", False),
    (None, True), ("", True), ("${data.aws_availability_zones.a.names[0]}", True), ("var.az", True),
])
def test_standard_zone_rejects_only_literal_local_and_wavelength_zones(zone, safe):
    assert standard_zone(zone) is safe


@pytest.mark.parametrize("resource_type, values, blocked", [
    ("aws_instance", {}, False),
    ("aws_instance", {"tenancy": "default"}, False),
    ("aws_instance", {"tenancy": "dedicated"}, True),
    ("aws_instance", {"tenancy": "host"}, True),
    ("aws_instance", {"tenancy": "${var.tenancy}"}, True),
    ("aws_instance", {"instance_market_options": [{}]}, True),
    ("aws_instance", {"instance_market_options": []}, False),
    ("aws_instance", {"get_password_data": True}, True),
    ("aws_instance", {"get_password_data": False}, False),
    ("aws_instance", {"launch_template": [{"id": "lt-1"}]}, True),
    ("aws_instance", {"host_id": "h-1"}, True),
    ("aws_instance", {"capacity_reservation_specification": [{"capacity_reservation_preference": "open"}]}, True),
    ("aws_instance", {"availability_zone": "us-west-2-lax-1a"}, True),
    ("aws_instance", {"tenancy": UNKNOWN}, True),
    ("aws_db_instance", {"backup_target": "region"}, False),
    ("aws_db_instance", {"backup_target": "outposts"}, True),
    ("aws_db_instance", {"customer_owned_ip_enabled": True}, True),
    ("aws_db_instance", {"customer_owned_ip_enabled": False}, False),
    ("aws_elasticache_replication_group", {"durability": "default"}, False),
    ("aws_elasticache_replication_group", {"durability": "sync"}, True),
    ("aws_elasticache_replication_group", {"node_group_configuration": [{"replica_count": 1}]}, True),
    ("aws_elasticache_replication_group", {"global_replication_group_id": "gr-1"}, True),
    ("aws_elasticache_replication_group", {"data_tiering_enabled": True}, False),
    ("aws_elasticache_replication_group", {"data_tiering_enabled": "${var.t}"}, True),
    ("aws_redshift_cluster", {"snapshot_identifier": "s-1"}, True),
    ("aws_redshift_cluster", {"snapshot_cluster_identifier": "c-1"}, True),
    ("aws_ebs_volume", {"outpost_arn": "arn:aws:outposts:::outpost/op-1"}, True),
    ("aws_eip", {"domain": "standard"}, True),
    ("aws_lb", {"minimum_load_balancer_capacity": [{"capacity_units": 100}]}, True),
])
def test_guard_table_blocks_unmodeled_price_drivers(resource_type, values, blocked):
    assert (guard_violation(resource_type, values) is not None) is blocked


def test_every_guard_has_a_reason_and_the_plan_scanner_is_derived_from_the_table():
    for resource_type, guards in GUARDS.items():
        assert len({g.attribute for g in guards}) == len(guards), resource_type
        assert all(g.reason.endswith(".") for g in guards)
        scanned = set(_PRICE_BLOCKERS.get(resource_type, ())) | set(_PRICE_CONTEXT.get(resource_type, ()))
        assert scanned == set(guard_attributes(resource_type)), resource_type
    # The availability zone is context: an unknown zone is not a blocker, a literal special zone is.
    assert "availability_zone" in _PRICE_CONTEXT["aws_instance"]
    assert "availability_zone" not in _PRICE_BLOCKERS["aws_instance"]


def test_priced_arguments_are_masked_and_never_overlap_the_blockers():
    for resource_type, priced in _PRICED_ARGUMENTS.items():
        assert not set(priced) & set(_PRICE_BLOCKERS.get(resource_type, ())), resource_type


# ----------------------------------------------------------------------------- provider defaults


def test_every_default_cites_its_source_and_targets_a_modeled_argument():
    for rule in DEFAULTS:
        assert rule.source.startswith("https://"), rule
        assert rule.argument in default_arguments(rule.resource_type)


def test_defaults_apply_only_when_the_configuration_provably_omits_the_argument():
    omitted = frozenset({"replication_group_id", "node_type"})
    result = apply_defaults("aws_elasticache_replication_group", {"node_type": "cache.t3.micro"}, omitted)
    assert result["engine"] == "redis" and result["num_cache_clusters"] == 1
    # Configured (even as an unresolved reference): the plan value is never overridden.
    configured = frozenset({"engine", "num_cache_clusters", "node_type"})
    assert apply_defaults("aws_elasticache_replication_group", {"node_type": "x"}, configured) == {"node_type": "x"}
    # Unavailable configuration: omission cannot be proven.
    assert apply_defaults("aws_elasticache_replication_group", {"node_type": "x"}, None) == {"node_type": "x"}
    # A value the plan already knows (for example from state) is kept.
    kept = apply_defaults("aws_db_instance", {"multi_az": True}, frozenset({"engine"}))
    assert kept["multi_az"] is True


@pytest.mark.parametrize("resource_type, configured, expected_absent", [
    # num_cache_clusters conflicts with the cluster-mode arguments, so defaulting it would invent a count.
    ("aws_elasticache_replication_group", frozenset({"num_node_groups"}), "num_cache_clusters"),
    ("aws_elasticache_replication_group", frozenset({"global_replication_group_id"}), "num_cache_clusters"),
    ("aws_nat_gateway", frozenset({"vpc_id"}), "availability_mode"),
    ("aws_nat_gateway", frozenset({"availability_zone_address"}), "availability_mode"),
    ("aws_eip", frozenset({"address"}), "public_ipv4_pool"),
    ("aws_eip", frozenset({"ipam_pool_id"}), "public_ipv4_pool"),
    ("aws_eip", frozenset({"customer_owned_ipv4_pool"}), "public_ipv4_pool"),
])
def test_defaults_are_withheld_when_a_conflicting_argument_is_configured(resource_type, configured, expected_absent):
    assert expected_absent not in apply_defaults(resource_type, {}, configured)


def test_gp3_baseline_applies_only_to_gp3_and_redshift_nodes_only_below_multi_node():
    assert apply_defaults("aws_ebs_volume", {"type": "gp3"}, frozenset())["iops"] == 3000
    assert apply_defaults("aws_ebs_volume", {"type": "gp3"}, frozenset())["throughput"] == 125
    assert "iops" not in apply_defaults("aws_ebs_volume", {"type": "io2"}, frozenset({"type"}))
    assert apply_defaults("aws_ebs_volume", {}, frozenset())["type"] == "gp2"
    assert "iops" not in apply_defaults("aws_ebs_volume", {}, frozenset())  # gp2 has no performance setting
    assert apply_defaults("aws_redshift_cluster", {}, frozenset())["number_of_nodes"] == 1
    assert "number_of_nodes" not in apply_defaults("aws_redshift_cluster", {"cluster_type": "multi-node"}, frozenset())
    assert apply_defaults("aws_sqs_queue", {}, frozenset())["fifo_queue"] is False
    assert "fifo_queue" not in apply_defaults("aws_sqs_queue", {}, frozenset({"fifo_queue"}))
    assert apply_defaults("aws_sns_topic", {}, frozenset())["fifo_topic"] is False
    assert apply_defaults("aws_cloudwatch_log_group", {}, frozenset())["log_group_class"] == "STANDARD"
    assert apply_defaults("aws_lambda_function", {}, frozenset()) == {"architectures": ["x86_64"], "memory_size": 128}
    assert apply_defaults("aws_dynamodb_table", {"billing_mode": "PAY_PER_REQUEST"}, frozenset({"billing_mode"})) == {
        "billing_mode": "PAY_PER_REQUEST", "table_class": "STANDARD",
    }
    assert apply_defaults("aws_dynamodb_table", {}, frozenset()) == {
        "billing_mode": "PROVISIONED", "table_class": "STANDARD",
    }
    assert apply_defaults("aws_flow_log", {}, frozenset()) == {"log_destination_type": "cloud-watch-logs"}


def test_static_values_treats_explicit_null_as_omitted_for_provider_defaults():
    from optimizemycosts.scanner.static_cost import _static_values

    ebs = _static_values("aws_ebs_volume", {"size": 20, "type": None})
    assert ebs["type"] == "gp2"
    nat_null_vpc = _static_values("aws_nat_gateway", {"vpc_id": None, "connectivity_type": None})
    assert nat_null_vpc["availability_mode"] == "zonal" and nat_null_vpc["connectivity_type"] == "public"
    nat_ref_vpc = _static_values("aws_nat_gateway", {"vpc_id": "${aws_vpc.main.id}"})
    assert "availability_mode" not in nat_ref_vpc


# ----------------------------------------------------------------------- operating-system assumption

ONE_INSTANCE = 'provider "aws" {\n  region = "us-east-1"\n}\nresource "aws_instance" "web" {\n  instance_type = "m5.large"\n}\n'


def _estimate(tmp_path, *flags):
    (tmp_path / "main.tf").write_text(ONE_INSTANCE)
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--json", *flags])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_assume_os_default_flag_and_none_are_reported_in_every_json_report(tmp_path):
    default = _estimate(tmp_path)
    assumption = default["cost_completeness"]["assumptions"][0]
    assert (assumption["id"], assumption["value"], assumption["source"], assumption["applies_to_resources"]) == (
        "operating_system", "linux", "default", 1
    )
    assert "--assume-os none" in assumption["effect"]
    explicit = _estimate(tmp_path, "--assume-os", "linux")
    assert explicit["cost_completeness"]["assumptions"][0]["source"] == "--assume-os"
    none = _estimate(tmp_path, "--assume-os", "none")
    assert none["cost_completeness"]["assumptions"] == []
    assert none["cost_completeness"]["unknown_resources"] == ["aws_instance.web"]
    assert none["resources"][0]["monthly_usd"] is None
    assert default["resources"][0]["monthly_usd"] is not None


def test_assume_os_rejects_a_value_that_would_pretend_to_know_the_os(tmp_path):
    (tmp_path / "main.tf").write_text(ONE_INSTANCE)
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--assume-os", "windows"])
    assert result.exit_code != 0


def test_assumption_is_shown_in_terminal_markdown_and_pr_comment_but_only_when_applied(tmp_path):
    from scripts.render_plan_comment import render

    plan = "tests/fixtures/terraform/real/ec2-plan.json"
    runner = CliRunner()
    terminal = runner.invoke(app, ["scan-plan", plan, "--offline"])
    assert re.search(r"Assumption \(operating_system = linux, default, \d+ resource", terminal.output)
    markdown = runner.invoke(app, ["scan-plan", plan, "--offline", "--format", "markdown"])
    assert "Assumption `operating_system = linux`" in markdown.output
    payload = json.loads(runner.invoke(app, ["scan-plan", plan, "--offline", "--json"]).output)
    assert "Assumption `operating_system = linux`" in render(payload)
    assert payload["cost_completeness"]["assumptions"][0]["applies_to_resources"] == 5
    # No EC2 priced: nothing was assumed, so nothing is reported.
    no_ec2 = runner.invoke(app, ["scan-plan", "tests/fixtures/terraform/real/data-services-plan.json", "--offline", "--json"])
    assert json.loads(no_ec2.output)["cost_completeness"]["assumptions"] == []
    none = json.loads(runner.invoke(app, ["scan-plan", plan, "--offline", "--assume-os", "none", "--json"]).output)
    assert none["cost_completeness"]["assumptions"] == []
    assert none["cost_completeness"]["counts"]["priced"] == 0


def test_cost_gate_does_not_count_instances_left_unknown_by_assume_os_none():
    runner = CliRunner()
    plan = "tests/fixtures/terraform/real/ec2-plan.json"
    known = runner.invoke(app, ["scan-plan", plan, "--offline", "--json", "--fail-on-cost-increase", "1"])
    assert known.exit_code == 1  # known increases above the threshold
    unknown = runner.invoke(
        app, ["scan-plan", plan, "--offline", "--json", "--assume-os", "none", "--fail-on-cost-increase", "1"]
    )
    assert unknown.exit_code == 0
    assert "does not guarantee" in json.loads(unknown.output)["cost_completeness"]["gate_notice"]

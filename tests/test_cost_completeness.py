"""Known subtotals must stay separate from unknown costs in every report format."""

import csv
import io
import json

from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.models import Category, Finding, Severity
from optimizemycosts.report.completeness import plan_completeness, static_completeness
from optimizemycosts.report.terminal import render_csv, render_markdown, render_report, render_sarif


def _finding(name, before, after, support=None):
    return Finding(
        category=Category.COST_CHANGE, severity=Severity.INFO, title=f"'{name}' change",
        description="d", file="plan.json", resource_type="aws_instance", resource_name=name,
        region="us-east-1", current_monthly_cost=before, optimized_monthly_cost=after,
        meta={"pricing_support": support} if support else {},
    )


def _mixed():
    return [
        _finding("aws_instance.known", 0.0, 70.0),
        _finding("aws_nat_gateway.unknown", None, None, "usage-based-unpriced"),
        _finding("aws_vpc.free", 0.0, 0.0, "no-direct-charge"),
    ]


def test_plan_completeness_separates_known_subtotal_from_unknown():
    result = plan_completeness(_mixed(), unsupported_changes=1)
    assert result["known_monthly_change_usd"] == 70.0
    assert result["known_monthly_increase_usd"] == 70.0
    assert result["counts"] == {
        "priced": 1, "no_direct_charge": 1, "not_created": 0, "unknown": 1,
        "unsupported_resource_changes": 1,
    }
    assert result["unknown_resources"] == ["aws_nat_gateway.unknown"]
    assert result["is_complete"] is False
    assert "not zero cost" in result["notice"]
    assert "does not guarantee" in result["gate_notice"]


def test_plan_completeness_is_complete_only_without_unknowns():
    result = plan_completeness([_finding("aws_instance.a", 0.0, 10.0)])
    assert result["is_complete"] is True


def test_partial_plan_cost_and_manual_scenario_are_not_complete():
    partial = _finding("aws_instance.partial", 0.0, 10.0)
    partial.meta["excluded_components"] = [{"name": "data_transfer"}]
    scenario = _finding("aws_instance.scenario", 0.0, 5.0, "manual-scenario")
    result = plan_completeness([partial, scenario])
    assert result["known_monthly_change_usd"] == 15.0
    assert result["known_monthly_increase_usd"] == 10.0
    assert result["counts"]["unknown"] == 0
    assert result["partial_resources"] == ["aws_instance.partial", "aws_instance.scenario"]
    assert result["is_complete"] is False
    assert "excluded" in result["gate_notice"]
    payload = json.loads(render_report([partial, scenario], json_output=True))
    markdown = render_markdown(payload)
    assert "Complete: **no**" in markdown
    assert "partial or scenario: `aws_instance.partial`" in markdown


def test_partial_static_cost_and_scenarios_are_not_complete():
    rows = [
        {"address": "partial", "status": "partial", "monthly_usd": 10.0},
        {"address": "scenario", "status": "scenario", "monthly_usd": 5.0},
        {"address": "manual", "status": "manual-scenario", "monthly_usd": 2.0},
    ]
    result = static_completeness(rows)
    assert result["known_subtotal_monthly_usd"] == 17.0
    assert result["counts"]["unknown"] == 0
    assert result["partial_resources"] == ["manual", "partial", "scenario"]
    assert result["is_complete"] is False


def test_static_completeness_counts_each_status():
    rows = [
        {"address": "a", "status": "partial", "monthly_usd": 10.5},
        {"address": "b", "status": "no-direct-charge", "monthly_usd": 0.0},
        {"address": "c", "status": "unknown", "monthly_usd": None},
        {"address": "d", "status": "not-created", "monthly_usd": 0.0},
    ]
    result = static_completeness(rows)
    assert result["known_subtotal_monthly_usd"] == 10.5
    assert result["counts"]["unknown"] == 1 and result["counts"]["not_created"] == 1
    assert result["unknown_resources"] == ["c"]
    assert result["is_complete"] is False


def _payload():
    return json.loads(render_report(_mixed(), json_output=True, unsupported_aws_resource_changes=1))


def test_json_markdown_csv_and_sarif_expose_unknowns():
    payload = _payload()
    assert payload["cost_completeness"]["counts"]["unknown"] == 1

    markdown = render_markdown(payload)
    assert "Cost completeness" in markdown and "aws_nat_gateway.unknown" in markdown
    assert "Complete: **no**" in markdown and "does not guarantee" in markdown

    rows = list(csv.DictReader(io.StringIO(render_csv(payload))))
    status = {row["resource_name"]: row["pricing_status"] for row in rows}
    assert status == {
        "aws_instance.known": "priced", "aws_nat_gateway.unknown": "unknown",
        "aws_vpc.free": "no-direct-charge",
    }

    sarif = json.loads(render_sarif(payload))
    run = sarif["runs"][0]
    rule_ids = {result["ruleId"] for result in run["results"]}
    assert "optimizemycosts/unpriced-resource" in rule_ids
    assert run["properties"]["cost_completeness"]["is_complete"] is False


def test_cli_gate_passes_with_unknown_but_report_says_it_is_not_a_guarantee(tmp_path):
    plan = {
        "format_version": "1.2",
        "resource_changes": [{
            "address": "aws_unmodeled_thing.x", "mode": "managed", "type": "aws_unmodeled_thing",
            "change": {"actions": ["create"], "before": None, "after": {}},
        }],
    }
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    result = CliRunner().invoke(app, [
        "scan-plan", str(path), "--offline", "--json", "--fail-on-cost-increase", "1",
    ])
    assert result.exit_code == 0, result.output
    completeness = json.loads(result.output)["cost_completeness"]
    assert completeness["is_complete"] is False
    assert completeness["counts"]["unknown"] == 1
    assert "does not guarantee" in completeness["gate_notice"]


def test_cli_static_estimate_reports_unknown_count_and_incomplete(tmp_path):
    (tmp_path / "main.tf").write_text(
        'resource "aws_vpc" "v" {}\nresource "aws_unmodeled_thing" "u" {}\n'
    )
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    completeness = json.loads(result.output)["cost_completeness"]
    assert completeness["counts"]["unknown"] == 1
    assert completeness["counts"]["no_direct_charge"] == 1
    assert completeness["unknown_resources"] == ["aws_unmodeled_thing.u"]
    assert completeness["unknown_breakdown"] == {
        "usage_based": 0, "remote_modules": 0, "unresolved": 0, "unsupported": 1,
    }
    assert completeness["is_complete"] is False


def test_cli_static_estimate_reports_a_priced_partial_resource_as_incomplete(tmp_path):
    (tmp_path / "main.tf").write_text(
        'provider "aws" { region = "us-east-1" }\nresource "aws_kms_key" "key" {}\n'
    )
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    completeness = json.loads(result.output)["cost_completeness"]
    assert completeness["known_subtotal_monthly_usd"] > 0
    assert completeness["counts"]["unknown"] == 0
    assert completeness["partial_resources"] == ["aws_kms_key.key"]
    assert completeness["is_complete"] is False


def test_cli_static_estimate_classifies_usage_based_unresolved_and_unsupported_unknowns(tmp_path):
    (tmp_path / "main.tf").write_text("""
        provider "aws" { region = var.region }
        module "remote" { source = "terraform-aws-modules/vpc/aws" }
        resource "aws_s3_bucket" "data" {}
        resource "aws_route53_record" "dns" { for_each = var.domains }
        resource "aws_instance" "server" { instance_type = "t3.micro" }
        resource "aws_unmodeled_thing" "u" {}
    """)
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    rows = {r["address"]: r for r in payload["resources"]}
    # Usage-based types keep their usage-based classification even when region or for_each is unresolved.
    assert rows["aws_s3_bucket.data"]["unknown_category"] == "usage-based"
    assert rows["aws_route53_record.dns"]["unknown_category"] == "usage-based"
    assert "for_each" in rows["aws_route53_record.dns"]["reason"]
    assert rows["module.remote"]["unknown_category"] == "remote-module"
    assert rows["aws_instance.server"]["unknown_category"] == "unresolved"
    assert rows["aws_unmodeled_thing.u"]["unknown_category"] == "unresolved"
    assert payload["cost_completeness"]["unknown_breakdown"] == {
        "usage_based": 2, "remote_modules": 1, "unresolved": 2, "unsupported": 0,
    }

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
    assert completeness["is_complete"] is False

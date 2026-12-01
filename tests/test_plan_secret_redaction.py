"""Sentinel secrets in plan values must not reach any report format or error path."""

import json

import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app

SENTINELS = ("SENTINEL-PW-123", "SENTINEL-TAG-456", "SENTINEL-NESTED-789", "SENTINEL-UNK-000")


def _plan(tmp_path):
    plan = {"format_version": "1.2", "resource_changes": [
        {"address": "aws_db_instance.db", "mode": "managed", "type": "aws_db_instance", "name": "db",
         "change": {
             "actions": ["create"], "before": None,
             "after": {
                 "instance_class": "db.t3.micro", "engine": "mysql", "allocated_storage": 20,
                 "password": SENTINELS[0], "tags": {"token": SENTINELS[1]},
                 "master_user_secret": [{"kms_key_id": SENTINELS[2]}],
             },
             "after_sensitive": {"password": True, "tags": {"token": True},
                                 "master_user_secret": [{"kms_key_id": True}]},
             "after_unknown": {}}},
        {"address": "aws_unknown_thing.secret", "mode": "managed", "type": "aws_unknown_thing",
         "name": "secret",
         "change": {"actions": ["create"], "before": None, "after": {"api_key": SENTINELS[3]},
                    "after_sensitive": {"api_key": True}}},
    ]}
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    return path


@pytest.mark.parametrize("output_format", ["terminal", "json", "markdown", "csv", "sarif"])
def test_sentinel_secrets_never_appear_in_reports(tmp_path, output_format):
    result = CliRunner().invoke(
        app, ["scan-plan", str(_plan(tmp_path)), "--offline", "--format", output_format]
    )
    assert result.exit_code == 0, result.output
    for sentinel in SENTINELS:
        assert sentinel not in result.output


def test_sentinel_secrets_never_appear_in_pr_comment(tmp_path):
    from scripts.render_plan_comment import render

    result = CliRunner().invoke(app, ["scan-plan", str(_plan(tmp_path)), "--offline", "--json"])
    markdown = render(json.loads(result.output))
    for sentinel in SENTINELS:
        assert sentinel not in markdown

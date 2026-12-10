from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
ACTION_YML = REPO_ROOT / "action.yml"
ACTION_RUN = REPO_ROOT / "action" / "run.py"


def _load_action_module():
    spec = importlib.util.spec_from_file_location("omc_github_action_run", ACTION_RUN)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_action_yml_has_valid_marketplace_metadata():
    data = yaml.safe_load(ACTION_YML.read_text(encoding="utf-8"))
    assert data["name"]
    assert data["description"]
    assert data["branding"]["icon"] == "dollar-sign"
    assert data["branding"]["color"] == "green"
    assert data["runs"]["using"] == "composite"
    for required_input in ("plan", "path", "fail-on-cost-increase", "comment", "comment-tag", "offline", "fetch"):
        assert required_input in data["inputs"]
    for required_output in ("monthly-change-usd", "monthly-subtotal-usd", "priced-count", "unknown-count", "is-complete", "report-path"):
        assert required_output in data["outputs"]


def test_docker_command_is_airgapped_and_readonly_by_default(tmp_path: Path):
    mod = _load_action_module()
    cmd = mod.build_docker_command(
        image="ghcr.io/kaanthealien/optimizemycosts:1",
        workspace=tmp_path,
        cli_args=["scan-plan", "/workspace/plan.json", "--offline"],
        allow_network=False,
    )
    assert "--read-only" in cmd
    assert "--network" in cmd and "none" in cmd
    assert f"{tmp_path.resolve()}:/workspace:ro" in cmd

    cmd_net = mod.build_docker_command(
        image="ghcr.io/kaanthealien/optimizemycosts:1",
        workspace=tmp_path,
        cli_args=["estimate", "/workspace", "--fetch"],
        allow_network=True,
    )
    assert "--read-only" in cmd_net
    assert "--network" not in cmd_net
    assert "--tmpfs" in cmd_net


def test_resolve_workspace_path_blocks_traversal(tmp_path: Path):
    mod = _load_action_module()
    inside = tmp_path / "infra" / "plan.json"
    inside.parent.mkdir(parents=True)
    inside.write_text("{}", encoding="utf-8")

    assert mod._resolve_workspace_path("infra/plan.json", tmp_path, "plan") == "/workspace/infra/plan.json"
    assert mod._resolve_workspace_path(".", tmp_path, "path") == "/workspace"

    with pytest.raises(ValueError, match="GITHUB_WORKSPACE"):
        mod._resolve_workspace_path("../outside.json", tmp_path, "plan")


def test_sanitize_comment_tag_and_sticky_marker():
    mod = _load_action_module()
    assert mod.sanitize_comment_tag("prod/eu-central-1 --> hack") == "prod-eu-central-1-----hack"
    assert mod.sanitize_comment_tag("   ") == "default"

    body = mod.format_sticky_comment("# Report", "prod-eu", gate_failed=True)
    assert body.startswith("<!-- optimizemycosts:sticky-comment:prod-eu -->\n")
    assert "fail-on-cost-increase" in body
    assert "# Report" in body


def test_upsert_sticky_comment_creates_then_updates(monkeypatch: pytest.MonkeyPatch):
    mod = _load_action_module()
    calls: list[tuple[str, str, Any]] = []

    def fake_create(url: str, token: str, method: str = "GET", payload: Any = None):
        calls.append((method, url, payload))
        if method == "GET":
            return [{"id": 10, "body": "<!-- optimizemycosts:sticky-comment:other -->\nold"}]
        return {"id": 42}

    monkeypatch.setattr(mod, "_github_api_request", fake_create)
    res = mod.upsert_sticky_comment(
        api_url="https://api.github.com",
        repo="kaanthealien/optimizemycosts",
        pr_number=7,
        token="tok",
        comment_tag="default",
        body="<!-- optimizemycosts:sticky-comment:default -->\nhello",
    )
    assert res == "created:42"
    assert calls[-1][0] == "POST"
    assert calls[-1][1].endswith("/repos/kaanthealien/optimizemycosts/issues/7/comments")

    calls.clear()

    def fake_update(url: str, token: str, method: str = "GET", payload: Any = None):
        calls.append((method, url, payload))
        if method == "GET":
            return [{"id": 99, "body": "<!-- optimizemycosts:sticky-comment:default -->\nold"}]
        return {"id": 99}

    monkeypatch.setattr(mod, "_github_api_request", fake_update)
    res2 = mod.upsert_sticky_comment(
        api_url="https://api.github.com",
        repo="kaanthealien/optimizemycosts",
        pr_number=7,
        token="tok",
        comment_tag="default",
        body="<!-- optimizemycosts:sticky-comment:default -->\nupdated",
    )
    assert res2 == "updated:99"
    assert calls[-1][0] == "PATCH"
    assert calls[-1][1].endswith("/repos/kaanthealien/optimizemycosts/issues/comments/99")


def test_action_e2e_plan_mode_posts_sticky_comment_even_when_gate_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mod = _load_action_module()
    omc_bin = Path(sys.executable).parent / "optimizemycosts"
    if not omc_bin.exists():
        pytest.skip("optimizemycosts console script not found next to python")

    output_file = tmp_path / "github_output.txt"
    summary_file = tmp_path / "github_summary.md"
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps({"pull_request": {"number": 12}}), encoding="utf-8")

    posted: list[dict[str, Any]] = []

    def fake_upsert(**kwargs):
        posted.append(kwargs)
        return "created:101"

    monkeypatch.setattr(mod, "upsert_sticky_comment", fake_upsert)
    monkeypatch.setenv("OMC_ACTION_BINARY", str(omc_bin))
    monkeypatch.setenv("GITHUB_WORKSPACE", str(REPO_ROOT))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_REPOSITORY", "kaanthealien/optimizemycosts")
    monkeypatch.setenv("INPUT_PLAN", "examples/terraform-plan.json")
    monkeypatch.setenv("INPUT_PATH", "")
    monkeypatch.setenv("INPUT_OFFLINE", "true")
    monkeypatch.setenv("INPUT_FAIL_ON_COST_INCREASE", "10")
    monkeypatch.setenv("INPUT_COMMENT", "true")
    monkeypatch.setenv("INPUT_COMMENT_TAG", "staging")
    monkeypatch.setenv("INPUT_GITHUB_TOKEN", "fake-token")

    rc = mod.main()
    assert rc != 0
    assert len(posted) == 1
    assert posted[0]["pr_number"] == 12
    assert posted[0]["comment_tag"] == "staging"
    assert "<!-- optimizemycosts:sticky-comment:staging -->" in posted[0]["body"]
    assert "fail-on-cost-increase" in posted[0]["body"]
    assert "$+74.78" in posted[0]["body"]

    outputs = dict(line.split("=", 1) for line in output_file.read_text().splitlines() if "=" in line)
    assert outputs["monthly-change-usd"] == "74.78"
    assert outputs["priced-count"] == "4"
    assert outputs["unknown-count"] == "2"
    assert Path(outputs["report-path"]).is_file()
    assert "$+74.78" in summary_file.read_text()


def test_action_e2e_static_path_mode_renders_markdown_and_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mod = _load_action_module()
    omc_bin = Path(sys.executable).parent / "optimizemycosts"
    if not omc_bin.exists():
        pytest.skip("optimizemycosts console script not found next to python")

    output_file = tmp_path / "github_output.txt"
    summary_file = tmp_path / "github_summary.md"

    monkeypatch.setenv("OMC_ACTION_BINARY", str(omc_bin))
    monkeypatch.setenv("GITHUB_WORKSPACE", str(REPO_ROOT))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    monkeypatch.setenv("INPUT_PLAN", "")
    monkeypatch.setenv("INPUT_PATH", "examples")
    monkeypatch.setenv("INPUT_OFFLINE", "true")
    monkeypatch.setenv("INPUT_COMMENT", "false")
    monkeypatch.setenv("INPUT_COMMENT_TAG", "static")

    rc = mod.main()
    assert rc == 0

    outputs = dict(line.split("=", 1) for line in output_file.read_text().splitlines() if "=" in line)
    assert outputs["monthly-subtotal-usd"] == "193.96"
    assert outputs["priced-count"] == "6"
    assert outputs["unknown-count"] == "1"

    summary = summary_file.read_text()
    assert "$193.96/mo" in summary
    assert "$19.07/mo" in summary
    assert "aws_instance.web_server" in summary

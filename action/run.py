#!/usr/bin/env python3
"""Composite GitHub Action runner for OptimizeMyCosts.

Runs OptimizeMyCosts inside its hardened rootless Docker image (read-only
workspace mount, --network none by default), emits structured workflow outputs
and a GitHub Actions job summary, and posts/updates a single sticky PR comment.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MARKER_PREFIX = "<!-- optimizemycosts:sticky-comment:"
MARKER_SUFFIX = " -->"
MAX_COMMENT_CHARS = 65000


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _resolve_workspace_path(raw: str, workspace: Path, label: str) -> str:
    """Resolve a user input path inside GITHUB_WORKSPACE and return /workspace/<rel>."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError(f"Input '{label}' must not be empty.")
    ws_resolved = workspace.resolve()
    candidate = Path(cleaned)
    if candidate.is_absolute():
        target = candidate.resolve()
    else:
        target = (ws_resolved / candidate).resolve()
    try:
        rel = target.relative_to(ws_resolved)
    except ValueError as exc:
        raise ValueError(
            f"Input '{label}' ({raw!r}) must stay inside GITHUB_WORKSPACE ({ws_resolved})."
        ) from exc
    if not target.exists():
        raise ValueError(f"Input '{label}' path does not exist: {target}")
    rel_posix = rel.as_posix()
    return "/workspace" if rel_posix == "." else f"/workspace/{rel_posix}"


def build_cli_args(
    *,
    mode: str,
    target_in_container: str,
    output_format: str,
    region: str = "",
    fail_on_cost_increase: str = "",
    offline: bool = True,
    fetch: bool = False,
    pricing_source: str = "public",
    catalog_url: str = "",
    assume_os: str = "linux",
    usage_file_in_container: str = "",
    usage_profile: str = "",
) -> list[str]:
    """Build OptimizeMyCosts CLI arguments (without the docker/binary prefix)."""
    if mode == "plan":
        args = ["scan-plan", target_in_container]
        if output_format == "json":
            args.append("--json")
        else:
            args.extend(["--format", output_format])
        if fail_on_cost_increase:
            args.extend(["--fail-on-cost-increase", fail_on_cost_increase])
    elif mode == "path":
        args = ["estimate", target_in_container]
        if output_format == "json":
            args.append("--json")
        if usage_file_in_container:
            args.extend(["--usage-file", usage_file_in_container])
        if usage_profile:
            args.extend(["--usage-profile", usage_profile])
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    if region:
        args.extend(["--region", region])
    if pricing_source and pricing_source != "public":
        args.extend(["--pricing-source", pricing_source])
    if catalog_url:
        args.extend(["--catalog-url", catalog_url])
    if assume_os:
        args.extend(["--assume-os", assume_os])
    if fetch:
        args.append("--fetch")
    elif offline:
        args.append("--offline")
    return args


def build_docker_command(
    *,
    image: str,
    workspace: Path,
    cli_args: list[str],
    allow_network: bool,
) -> list[str]:
    cmd = [
        "docker",
        "run",
        "--rm",
        "--read-only",
        "-v",
        f"{workspace.resolve()}:/workspace:ro",
    ]
    if allow_network:
        # Provide a writable tmpfs cache when fetching public price shards.
        cmd.extend(["--tmpfs", "/home/omc/.cache:rw,size=256m"])
    else:
        cmd.extend(["--network", "none"])
    cmd.append(image)
    cmd.extend(cli_args)
    return cmd


def render_estimate_markdown(data: dict[str, Any], target_label: str) -> str:
    """Render a clean Markdown PR report from `optimizemycosts estimate --json`."""
    cc = data.get("cost_completeness") or {}
    counts = cc.get("counts") or {}
    subtotal = cc.get("known_subtotal_monthly_usd", 0.0)
    priced = counts.get("priced", 0)
    no_charge = counts.get("no_direct_charge", 0)
    unknown = counts.get("unknown", 0)
    is_complete = bool(cc.get("is_complete", False))
    resources = data.get("resources") or []

    lines: list[str] = [
        f"# OptimizeMyCosts static estimate (`{target_label}`)",
        "",
        f"- Known monthly subtotal (modeled components only): **${subtotal:,.2f}/mo**",
        f"- Resources: **{priced}** priced · **{no_charge}** no direct charge · **{unknown}** unknown · complete: **{'yes' if is_complete else 'no'}**",
    ]
    if data.get("pricing_source"):
        lines.append(f"- Pricing source: `{data['pricing_source']}`")
    if data.get("catalog_publication_date"):
        lines.append(f"- Catalog publication date: `{data['catalog_publication_date']}`")

    visible_resources = [
        r for r in resources if r.get("status") != "not_created"
    ]
    if visible_resources:
        lines.extend(
            [
                "",
                "| Resource | Region | USD/mo | Status | Notes |",
                "|---|---|---:|---|---|",
            ]
        )
        for res in visible_resources[:50]:
            addr = str(res.get("address") or res.get("resource") or "—")
            reg = str(res.get("region") or "—")
            monthly = res.get("monthly_usd")
            if monthly is None:
                cost_str = "—"
            else:
                cost_str = f"${float(monthly):,.2f}"
            status = str(res.get("status") or "unknown")
            note = str(res.get("reason") or res.get("note") or "—").replace("\n", " ")
            if len(note) > 120:
                note = note[:117] + "..."
            lines.append(f"| `{addr}` | `{reg}` | {cost_str} | `{status}` | {note} |")
        if len(visible_resources) > 50:
            lines.append(
                f"| *… (+{len(visible_resources) - 50} more resources)* | | | | |"
            )

    rec_summary = data.get("recommendation_summary") or {}
    rec_count = rec_summary.get("count") or 0
    price_savings = rec_summary.get("price_monthly_savings_usd") or 0.0
    if rec_count:
        lines.extend(
            [
                "",
                f"💡 **Recommendations:** {rec_count} (price-based savings up to **${float(price_savings):,.2f}/mo**)",
            ]
        )

    notice = cc.get("notice")
    if notice:
        lines.extend(["", f"> {notice}"])

    return "\n".join(lines)


def sanitize_comment_tag(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "-", raw.strip())
    return cleaned.strip("-") or "default"


def format_sticky_comment(report_md: str, comment_tag: str, gate_failed: bool) -> str:
    safe_tag = sanitize_comment_tag(comment_tag)
    marker = f"{MARKER_PREFIX}{safe_tag}{MARKER_SUFFIX}"
    banner = ""
    if gate_failed:
        banner = "> [!WARNING]\n> Cost increase exceeded the configured `fail-on-cost-increase` threshold.\n\n"
    body = f"{marker}\n{banner}{report_md.strip()}\n"
    if len(body) > MAX_COMMENT_CHARS:
        truncation_notice = "\n\n> *Report truncated to fit GitHub comment size limits.*\n"
        body = body[: MAX_COMMENT_CHARS - len(truncation_notice)] + truncation_notice
    return body


def _github_api_request(
    url: str,
    token: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "optimizemycosts-action",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else None


def _get_pr_number(event_path: str | None) -> int | None:
    if not event_path or not Path(event_path).is_file():
        return None
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    pr = event.get("pull_request")
    if isinstance(pr, dict) and isinstance(pr.get("number"), int):
        return pr["number"]
    issue = event.get("issue")
    if isinstance(issue, dict) and issue.get("pull_request") and isinstance(issue.get("number"), int):
        return issue["number"]
    return None


def upsert_sticky_comment(
    *,
    api_url: str,
    repo: str,
    pr_number: int,
    token: str,
    comment_tag: str,
    body: str,
) -> str:
    """Find an existing comment with the sticky marker and update it, or create a new one."""
    marker = f"{MARKER_PREFIX}{sanitize_comment_tag(comment_tag)}{MARKER_SUFFIX}"
    existing_id: int | None = None

    for page in range(1, 11):
        list_url = f"{api_url}/repos/{repo}/issues/{pr_number}/comments?per_page=100&page={page}"
        comments = _github_api_request(list_url, token, method="GET") or []
        for comment in comments:
            if isinstance(comment, dict) and marker in str(comment.get("body") or ""):
                existing_id = comment.get("id")
                break
        if existing_id is not None or len(comments) < 100:
            break

    if existing_id is not None:
        patch_url = f"{api_url}/repos/{repo}/issues/comments/{existing_id}"
        _github_api_request(patch_url, token, method="PATCH", payload={"body": body})
        return f"updated:{existing_id}"

    create_url = f"{api_url}/repos/{repo}/issues/{pr_number}/comments"
    created = _github_api_request(create_url, token, method="POST", payload={"body": body}) or {}
    return f"created:{created.get('id', '')}"


def _write_github_output(outputs: dict[str, str]) -> None:
    output_file = os.environ.get("GITHUB_OUTPUT")
    if not output_file:
        return
    with open(output_file, "a", encoding="utf-8") as fh:
        for key, value in outputs.items():
            fh.write(f"{key}={value}\n")


def _write_step_summary(markdown: str) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_file:
        return
    with open(summary_file, "a", encoding="utf-8") as fh:
        fh.write(markdown.strip() + "\n")


def _run_omc(
    *,
    cli_args: list[str],
    image: str,
    workspace: Path,
    allow_network: bool,
) -> subprocess.CompletedProcess[str]:
    override_bin = os.environ.get("OMC_ACTION_BINARY", "").strip()
    if override_bin:
        # Local/CI testing escape hatch: rewrite /workspace prefix to host workspace path.
        ws_str = str(workspace.resolve())
        local_args = [
            ws_str if a == "/workspace" else (ws_str + a[len("/workspace") :] if a.startswith("/workspace/") else a)
            for a in cli_args
        ]
        cmd = [override_bin, *local_args]
    else:
        cmd = build_docker_command(
            image=image,
            workspace=workspace,
            cli_args=cli_args,
            allow_network=allow_network,
        )
    return subprocess.run(cmd, capture_output=True, text=True)


def main() -> int:
    plan_input = os.environ.get("INPUT_PLAN", "").strip()
    path_input = os.environ.get("INPUT_PATH", "").strip()
    if bool(plan_input) == bool(path_input):
        print(
            "::error::Specify exactly one of 'plan' (Terraform plan JSON) or 'path' (Terraform/Terragrunt HCL directory).",
            file=sys.stderr,
        )
        return 1

    mode = "plan" if plan_input else "path"
    raw_target = plan_input if mode == "plan" else path_input
    workspace = Path(os.environ.get("GITHUB_WORKSPACE", os.getcwd()))

    region = os.environ.get("INPUT_REGION", "").strip()
    fail_on_cost_increase = os.environ.get("INPUT_FAIL_ON_COST_INCREASE", "").strip()
    fetch = _parse_bool(os.environ.get("INPUT_FETCH"), default=False)
    offline = _parse_bool(os.environ.get("INPUT_OFFLINE"), default=True)
    if fetch:
        offline = False
    pricing_source = os.environ.get("INPUT_PRICING_SOURCE", "public").strip() or "public"
    catalog_url = os.environ.get("INPUT_CATALOG_URL", "").strip()
    assume_os = os.environ.get("INPUT_ASSUME_OS", "linux").strip() or "linux"
    usage_file_raw = os.environ.get("INPUT_USAGE_FILE", "").strip()
    usage_profile = os.environ.get("INPUT_USAGE_PROFILE", "").strip()
    should_comment = _parse_bool(os.environ.get("INPUT_COMMENT"), default=True)
    comment_tag = sanitize_comment_tag(os.environ.get("INPUT_COMMENT_TAG", "default"))
    github_token = os.environ.get("INPUT_GITHUB_TOKEN", "").strip()
    image = os.environ.get("INPUT_IMAGE", "ghcr.io/kaanthealien/optimizemycosts:1").strip()

    try:
        target_in_container = _resolve_workspace_path(raw_target, workspace, mode)
        usage_file_in_container = (
            _resolve_workspace_path(usage_file_raw, workspace, "usage-file")
            if usage_file_raw
            else ""
        )
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1

    allow_network = fetch or (not offline) or (pricing_source != "public")

    # 1. Run JSON pass to collect structured outputs (and check cost gate in plan mode).
    json_args = build_cli_args(
        mode=mode,
        target_in_container=target_in_container,
        output_format="json",
        region=region,
        fail_on_cost_increase=fail_on_cost_increase if mode == "plan" else "",
        offline=offline,
        fetch=fetch,
        pricing_source=pricing_source,
        catalog_url=catalog_url,
        assume_os=assume_os,
        usage_file_in_container=usage_file_in_container,
        usage_profile=usage_profile,
    )
    json_proc = _run_omc(
        cli_args=json_args,
        image=image,
        workspace=workspace,
        allow_network=allow_network,
    )

    # Note: scan-plan with --fail-on-cost-increase exits non-zero AFTER printing JSON.
    if not json_proc.stdout.strip():
        print(json_proc.stderr or "OptimizeMyCosts produced no output.", file=sys.stderr)
        return json_proc.returncode or 1

    try:
        data = json.loads(json_proc.stdout)
    except json.JSONDecodeError as exc:
        print(f"::error::Failed to parse OptimizeMyCosts JSON output: {exc}", file=sys.stderr)
        print(json_proc.stdout, file=sys.stderr)
        print(json_proc.stderr, file=sys.stderr)
        return json_proc.returncode or 1

    gate_failed = json_proc.returncode != 0

    # 2. Produce Markdown report.
    if mode == "plan":
        md_args = build_cli_args(
            mode="plan",
            target_in_container=target_in_container,
            output_format="markdown",
            region=region,
            fail_on_cost_increase="",
            offline=offline,
            fetch=fetch,
            pricing_source=pricing_source,
            catalog_url=catalog_url,
            assume_os=assume_os,
        )
        md_proc = _run_omc(
            cli_args=md_args,
            image=image,
            workspace=workspace,
            allow_network=allow_network,
        )
        if md_proc.returncode != 0 or not md_proc.stdout.strip():
            print(md_proc.stderr or "Failed to generate Markdown report.", file=sys.stderr)
            return md_proc.returncode or 1
        report_md = md_proc.stdout
    else:
        report_md = render_estimate_markdown(data, raw_target)

    runner_temp = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    report_path = runner_temp / f"optimizemycosts-report-{comment_tag}.md"
    report_path.write_text(report_md, encoding="utf-8")

    cc = data.get("cost_completeness") or {}
    counts = cc.get("counts") or {}
    outputs = {
        "monthly-change-usd": ""
        if cc.get("known_monthly_change_usd") is None
        else f"{float(cc['known_monthly_change_usd']):.2f}",
        "monthly-subtotal-usd": ""
        if cc.get("known_subtotal_monthly_usd") is None
        else f"{float(cc['known_subtotal_monthly_usd']):.2f}",
        "priced-count": str(counts.get("priced", 0)),
        "unknown-count": str(counts.get("unknown", 0)),
        "is-complete": "true" if cc.get("is_complete") else "false",
        "report-path": str(report_path),
    }
    _write_github_output(outputs)
    _write_step_summary(report_md)

    # 3. Post or update sticky PR comment (even when cost gate failed!).
    if should_comment:
        pr_number = _get_pr_number(os.environ.get("GITHUB_EVENT_PATH"))
        repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
        if pr_number and repo and github_token:
            body = format_sticky_comment(report_md, comment_tag, gate_failed)
            try:
                result = upsert_sticky_comment(
                    api_url=api_url,
                    repo=repo,
                    pr_number=pr_number,
                    token=github_token,
                    comment_tag=comment_tag,
                    body=body,
                )
                print(f"OptimizeMyCosts sticky PR comment {result} on PR #{pr_number}.")
            except urllib.error.HTTPError as exc:
                print(
                    f"::warning::Could not post PR comment (HTTP {exc.code}). "
                    "Ensure the workflow grants 'pull-requests: write' permission.",
                    file=sys.stderr,
                )
            except Exception as exc:
                print(f"::warning::Could not post PR comment: {exc}", file=sys.stderr)
        elif pr_number and not github_token:
            print("::warning::Skipping PR comment because github-token is empty.", file=sys.stderr)

    if gate_failed:
        print(
            "::error::OptimizeMyCosts cost gate failed: known monthly increase exceeded threshold.",
            file=sys.stderr,
        )
        return json_proc.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

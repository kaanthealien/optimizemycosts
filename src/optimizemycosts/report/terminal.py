"""Rich terminal renderer.

Turns a list of Findings into cost, privacy/compliance, and quick-fix tables,
plus a savings summary panel.
Also supports JSON output for CI pipelines.
"""

from __future__ import annotations

import json
import csv
import io
from datetime import datetime, timezone
from typing import Iterable

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from optimizemycosts.models import Category, Currency, Finding, Severity
from optimizemycosts.report.completeness import finding_pricing_status, plan_completeness

SEVERITY_STYLE = {
    Severity.CRITICAL: "bold red",
    Severity.HIGH: "red",
    Severity.MEDIUM: "yellow",
    Severity.LOW: "dim",
    Severity.INFO: "cyan",
}

CATEGORY_LABEL = {
    Category.OVER_PROVISIONING: "Over-provisioning",
    Category.NETWORKING: "Networking",
    Category.STORAGE: "Storage",
    Category.AI_MODEL_CHOICE: "AI model choice",
    Category.COMPLIANCE_RISK: "Compliance risk",
    Category.DATA_TRANSFER: "Data transfer",
    Category.HARDCODED_SECRET: "Hardcoded secret",
    Category.COST_CHANGE: "Planned price change",
}


def _money(value: float | None, currency: Currency = Currency.USD) -> str:
    if value is None:
        return "—"
    symbol = "$" if currency == Currency.USD else "₺"
    return f"{symbol}{value:,.2f}"


def _signed_money(value: float | None, currency: Currency = Currency.USD) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else "-" if value < 0 else ""
    symbol = "$" if currency == Currency.USD else "₺"
    return f"{sign}{symbol}{abs(value):,.2f}"


def _fmt_location(f: Finding) -> str:
    if not f.file:
        return ""
    if f.line:
        return f"{f.file}:{f.line}"
    return f.file


def render_report(
    findings: Iterable[Finding],
    console: Console | None = None,
    *,
    region: str = "",
    json_output: bool = False,
    pricing_checked_at: str | None = None,
    pricing_source: str | None = None,
    catalog_published_at: str | None = None,
    unsupported_aws_resource_changes: int = 0,
    scan_mode: str = "terraform-source",
    pricing_note: str = "",
    plan_files: list[str] | None = None,
) -> str | None:
    findings = list(findings)
    scanned_at = datetime.now(timezone.utc).isoformat()

    if json_output:
        payload = {
            "region": region,
            "scanned_at": scanned_at,
            "scan_mode": scan_mode,
            "plan_files": plan_files or [],
            "pricing_checked_at": pricing_checked_at,
            "pricing_source": pricing_source,
            "catalog_published_at": catalog_published_at,
            "unsupported_aws_resource_changes": unsupported_aws_resource_changes,
            "pricing_note": pricing_note,
            "pricing_basis": (
                "Supported AWS On-Demand, storage, and fixed-hour catalog components "
                "are priced only when required plan values are known. This is not actual "
                "account spend; it excludes discounts, taxes, usage quantities, and "
                "usage-based charges that are absent from the plan."
            ),
            "summary": _summary(findings),
            "cost_completeness": plan_completeness(findings, unsupported_aws_resource_changes),
            "findings": [_finding_to_dict(f) for f in findings],
        }
        text = json.dumps(payload, indent=2, ensure_ascii=False)
        if console is not None:
            console.print_json(text)
        return text

    console = console or Console()
    _render_summary(console, findings, region)
    _render_completeness(console, plan_completeness(findings, unsupported_aws_resource_changes))
    console.print(f"[dim]Scan completed at: {scanned_at}[/dim]")
    if pricing_checked_at:
        console.print(f"[dim]AWS pricing catalog queried at: {pricing_checked_at}[/dim]")
    if pricing_source:
        console.print(f"[dim]Pricing source: {pricing_source}[/dim]")
    if catalog_published_at:
        console.print(f"[dim]Catalog publication date: {catalog_published_at}[/dim]")
    if unsupported_aws_resource_changes:
        console.print(
            "[yellow]Unsupported AWS resource changes skipped: "
            f"{unsupported_aws_resource_changes}[/yellow]"
        )
    if pricing_note:
        style = "bold yellow" if "--fetch" in pricing_note else "dim"
        console.print(f"[{style}]{pricing_note}[/{style}]")
    if plan_files is not None:
        console.print(f"[dim]Plan JSON inputs: {len(plan_files)}[/dim]")
    if findings:
        _render_cost_findings(console, findings)
        _render_compliance_findings(console, findings)
        _render_quick_fixes(console, findings)
        _render_cta(console)
    else:
        console.print("[green]No cost waste or compliance risks detected.[/green]")
    return None


def _render_cta(console: Console) -> None:
    console.print(
        Panel(
            "[bold cyan]Open source contribution[/bold cyan]\n"
            "[dim]Improve a resource adapter, pricing fixture, or Terragrunt integration.[/dim]\n"
            "https://github.com/optimizemycosts/optimizemycosts",
            border_style="cyan",
            title="Project",
        )
    )


def _summary(findings: list[Finding]) -> dict:
    by_severity: dict[str, int] = {}
    savings_by_resource: dict[tuple, float] = {}
    for f in findings:
        by_severity[f.severity.value] = by_severity.get(f.severity.value, 0) + 1
        s = f.estimated_monthly_savings
        if f.category == Category.COST_CHANGE:
            continue
        if s is not None:
            if f.resource_name:
                resource_key = (f.file, f.resource_type, f.resource_name, f.region)
            else:
                resource_key = (f.file, f.resource_type, f.title, f.line)
            savings_by_resource[resource_key] = max(
                savings_by_resource.get(resource_key, 0.0), s
            )
    total_savings = sum(savings_by_resource.values())
    has_savings = bool(savings_by_resource)
    return {
        "total_findings": len(findings),
        "by_severity": by_severity,
        "estimated_monthly_savings_usd": round(total_savings, 2) if has_savings else None,
    }


def _render_summary(console: Console, findings: list[Finding], region: str) -> None:
    s = _summary(findings)
    savings = s["estimated_monthly_savings_usd"]
    header = "OptimizeMyCosts — local scan results"
    if region:
        header += f"  ·  region: {region}"
    lines = [f"Findings: [bold]{s['total_findings']}[/bold]"]
    sev_chunks = [
        f"[{SEVERITY_STYLE[Severity(k)]}]{k}: {v}[/]"
        for k, v in s["by_severity"].items()
    ]
    if sev_chunks:
        lines.append("  ".join(sev_chunks))
    if savings is not None:
        lines.append(
            f"Potential price difference: [bold green]${savings:,.2f}/mo[/bold green]"
        )
    console.print(Panel("\n".join(lines), title=header, border_style="cyan"))


def _render_completeness(console: Console, completeness: dict) -> None:
    counts = completeness["counts"]
    if not (counts["priced"] or counts["unknown"] or counts["no_direct_charge"]
            or counts["unsupported_resource_changes"]):
        return
    console.print(
        f"Known monthly change (modeled components only): "
        f"${completeness['known_monthly_change_usd']:+,.2f}  ·  priced {counts['priced']}  ·  "
        f"no direct charge {counts['no_direct_charge']}  ·  unknown {counts['unknown']}"
    )
    for resource_type, names in completeness.get("excluded_components", {}).items():
        console.print(f"[dim]Not included for {resource_type}: {', '.join(names)}[/dim]")
    for address in completeness.get("partial_resources", []):
        console.print(f"[yellow]Partial or scenario: {address}[/yellow]")
    for assumption in completeness.get("assumptions", []):
        console.print(
            f"[yellow]Assumption ({assumption['id']} = {assumption['value']}, {assumption['source']}, "
            f"{assumption['applies_to_resources']} resource(s)): {assumption['effect']}[/yellow]"
        )
    if not completeness["is_complete"]:
        console.print(f"[yellow]{completeness['notice']}[/yellow]")
        console.print(f"[yellow]{completeness['gate_notice']}[/yellow]")


def _render_cost_findings(console: Console, findings: list[Finding]) -> None:
    rows = [
        f
        for f in findings
        if f.category
        in (
            Category.OVER_PROVISIONING,
            Category.NETWORKING,
            Category.STORAGE,
            Category.COST_CHANGE,
        )
    ]
    if not rows:
        return
    table = Table(title="Monthly cost estimate vs. alternative", title_style="bold", show_lines=True)
    table.add_column("File", style="dim", overflow="fold")
    table.add_column("Resource")
    table.add_column("Category")
    table.add_column("Current estimate", justify="right")
    table.add_column("Alternative", justify="right")
    table.add_column("Price difference", justify="right", style="green")
    table.add_column("Recommendation", overflow="fold")
    table.add_column("Evidence / assumptions", overflow="fold")

    for f in rows:
        if f.category == Category.COST_CHANGE:
            change = f.estimated_monthly_change
            change_text = _signed_money(change, f.current_currency)
            if change is not None:
                change_style = "red" if change > 0 else "green" if change < 0 else "dim"
                change_text = f"[{change_style}]{change_text}[/{change_style}]"
        else:
            change_text = _money(f.estimated_monthly_savings, f.current_currency)
        audit_details = f.evidence
        if f.assumptions:
            assumptions = "; ".join(f.assumptions)
            audit_details = f"{audit_details}\nAssumptions: {assumptions}" if audit_details else assumptions
        documentation_url = f.meta.get("documentation_url")
        if (
            isinstance(documentation_url, str)
            and documentation_url.startswith("https://")
            and documentation_url in audit_details
        ):
            audit_details = audit_details.replace(
                documentation_url,
                f"[link={documentation_url}]{documentation_url}[/link]",
            )
        catalog_pricing = f.meta.get("catalog_pricing", {})
        if catalog_pricing:
            dates = sorted(
                {
                    side.get("effective_date")
                    for side in (catalog_pricing.get("before"), catalog_pricing.get("after"))
                    if isinstance(side, dict) and side.get("effective_date")
                }
            )
            if dates:
                date_text = ", ".join(dates)
                audit_details = (
                    f"{audit_details}\nCatalog effective date(s): {date_text}"
                    if audit_details
                    else f"Catalog effective date(s): {date_text}"
                )
        table.add_row(
            _fmt_location(f),
            f.resource_name or "—",
            CATEGORY_LABEL.get(f.category, f.category.value),
            _money(f.current_monthly_cost, f.current_currency),
            _money(f.optimized_monthly_cost, f.current_currency),
            change_text,
            f.recommendation or "—",
            audit_details or "—",
        )
    console.print(table)
    console.print(
        "[dim]Estimate: Supported AWS On-Demand, storage, and fixed-hour catalog "
        "components are multiplied only when required plan values are known. This is "
        "not actual account spend; discounts, taxes, usage quantities, and usage-based "
        "charges absent from the plan are excluded. Recommendations for the same "
        "resource are not combined.[/dim]"
    )


def _render_compliance_findings(console: Console, findings: list[Finding]) -> None:
    rows = [f for f in findings if f.category == Category.COMPLIANCE_RISK]
    if not rows:
        return
    table = Table(title="Privacy & Compliance Risks", title_style="bold", show_lines=True)
    table.add_column("Severity")
    table.add_column("File", style="dim", overflow="fold")
    table.add_column("Description", overflow="fold")
    table.add_column("Recommendation", overflow="fold")
    for f in rows:
        table.add_row(
            f"[{SEVERITY_STYLE[f.severity]}]{f.severity.value}[/]",
            _fmt_location(f),
            f.description,
            f.recommendation or "—",
        )
    console.print(table)


def _render_quick_fixes(console: Console, findings: list[Finding]) -> None:
    rows = [
        f
        for f in findings
        if f.category
        in (Category.AI_MODEL_CHOICE, Category.DATA_TRANSFER, Category.HARDCODED_SECRET)
    ]
    if not rows:
        return
    table = Table(title="Quick Fix", title_style="bold", show_lines=True)
    table.add_column("Title")
    table.add_column("File", style="dim", overflow="fold")
    table.add_column("Recommendation", overflow="fold")
    for f in rows:
        table.add_row(f.title, _fmt_location(f), f.recommendation or "—")
    console.print(table)


def _finding_to_dict(f: Finding) -> dict:
    return {
        "category": f.category.value,
        "severity": f.severity.value,
        "title": f.title,
        "description": f.description,
        "file": f.file,
        "line": f.line,
        "resource_type": f.resource_type,
        "resource_name": f.resource_name,
        "region": f.region,
        "current_monthly_cost": f.current_monthly_cost,
        "optimized_monthly_cost": f.optimized_monthly_cost,
        "estimated_monthly_savings": f.estimated_monthly_savings,
        "estimated_monthly_change": f.estimated_monthly_change,
        "recommendation": f.recommendation,
        "evidence": f.evidence,
        "assumptions": f.assumptions,
        "meta": f.meta,
    }


def render_markdown(payload: dict) -> str:
    findings = payload.get("findings", [])
    summary = payload.get("summary", {})
    lines = [
        "# OptimizeMyCosts plan review",
        "",
        f"- Findings: **{summary.get('total_findings', len(findings))}**",
        f"- Pricing source: `{payload.get('pricing_source') or 'none'}`",
        f"- Catalog publication date: `{payload.get('catalog_publication_date') or payload.get('catalog_published_at') or 'unknown'}`",
        f"- Unsupported AWS resources: **{payload.get('unsupported_aws_resource_changes', 0)}**",
        "",
        "| Resource | Region | Current USD/mo | Proposed USD/mo | Change USD/mo | Reference |",
        "|---|---|---:|---:|---:|---|",
    ]
    for finding in findings:
        if finding.get("category") != "cost-change":
            continue
        before = finding.get("current_monthly_cost")
        after = finding.get("optimized_monthly_cost")
        change = finding.get("estimated_monthly_change")
        lines.append(
            "| "
            + " | ".join([
                str(finding.get("resource_name") or finding.get("title")),
                str(finding.get("region") or "unknown"),
                "—" if before is None else f"${before:,.2f}",
                "—" if after is None else f"${after:,.2f}",
                "—" if change is None else f"${change:+,.2f}",
                _markdown_reference(finding.get("meta", {})),
            ])
            + " |"
        )
    completeness = payload.get("cost_completeness")
    if isinstance(completeness, dict):
        counts = completeness.get("counts", {})
        lines.extend([
            "",
            "## Cost completeness",
            "",
            f"- Known monthly change (modeled components only): "
            f"**${completeness.get('known_monthly_change_usd', 0.0):+,.2f}**",
            f"- Priced: {counts.get('priced', 0)}, no direct charge: {counts.get('no_direct_charge', 0)}, "
            f"unknown: **{counts.get('unknown', 0)}**",
            f"- Complete: **{'yes' if completeness.get('is_complete') else 'no'}**",
        ])
        for name in completeness.get("unknown_resources", []):
            lines.append(f"  - unknown: `{name}`")
        for name in completeness.get("partial_resources", []):
            lines.append(f"  - partial or scenario: `{name}`")
        for resource_type, names in completeness.get("excluded_components", {}).items():
            lines.append(f"- Not included for `{resource_type}`: {', '.join(names)}")
        for assumption in completeness.get("assumptions", []):
            lines.append(
                f"- Assumption `{assumption['id']} = {assumption['value']}` ({assumption['source']}, "
                f"{assumption['applies_to_resources']} resource(s)): {assumption['effect']}"
            )
        lines.extend(["", f"> {completeness.get('notice', '')}", f"> {completeness.get('gate_notice', '')}"])
    lines.extend([
        "",
        "> Partial estimate. Unknown quantities and unsupported resources are never reported as zero cost.",
    ])
    return "\n".join(lines)


def _markdown_reference(meta: object) -> str:
    if not isinstance(meta, dict):
        return "—"
    url = meta.get("documentation_url")
    if not isinstance(url, str) or not url.startswith("https://"):
        return "—"
    return f"[AWS documentation]({url})"


def render_csv(payload: dict) -> str:
    output = io.StringIO()
    fields = [
        "resource_type",
        "resource_name",
        "region",
        "category",
        "pricing_status",
        "current_monthly_cost",
        "optimized_monthly_cost",
        "estimated_monthly_change",
        "evidence",
    ]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for finding in payload.get("findings", []):
        writer.writerow({
            field: (finding_pricing_status(finding) or "" if field == "pricing_status" else finding.get(field))
            for field in fields
        })
    return output.getvalue()


def render_sarif(payload: dict) -> str:
    results = []
    for finding in payload.get("findings", []):
        change = finding.get("estimated_monthly_change")
        if change is None:
            if finding_pricing_status(finding) == "unknown":
                results.append({
                    "ruleId": "optimizemycosts/unpriced-resource",
                    "level": "note",
                    "message": {
                        "text": (
                            f"{finding.get('resource_name') or finding.get('title')}: monthly cost is "
                            "unknown; it is not zero and is excluded from known totals and cost gates."
                        )
                    },
                    "locations": [{
                        "physicalLocation": {
                            "artifactLocation": {"uri": finding.get("file") or "plan.json"},
                        }
                    }],
                    "properties": finding,
                })
            continue
        results.append({
            "ruleId": "optimizemycosts/cost-change",
            "level": "warning" if change > 0 else "note",
            "message": {
                "text": (
                    f"{finding.get('resource_name')}: estimated monthly change "
                    f"${change:+,.2f}"
                )
            },
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": finding.get("file") or "plan.json"},
                }
            }],
            "properties": finding,
        })
    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{
            "tool": {
                "driver": {
                    "name": "OptimizeMyCosts",
                    "informationUri": "https://github.com/optimizemycosts/optimizemycosts",
                    "rules": [{
                        "id": "optimizemycosts/cost-change",
                        "shortDescription": {"text": "AWS plan cost change"},
                    }, {
                        "id": "optimizemycosts/unpriced-resource",
                        "shortDescription": {"text": "AWS resource with unknown monthly cost"},
                    }],
                }
            },
            "properties": {"cost_completeness": payload.get("cost_completeness")},
            "results": results,
        }],
    }
    return json.dumps(sarif, indent=2, ensure_ascii=False)

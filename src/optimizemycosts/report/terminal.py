"""Rich terminal renderer.

Turns a list of Findings into the three tables the brief specifies — cost
findings, KVKK risks, and quick-fix actions — plus a savings summary panel.
Also supports JSON output for CI pipelines.
"""

from __future__ import annotations

import json
from typing import Iterable

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from optimizemycosts.models import Category, Currency, Finding, Severity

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
    Category.KVKK_RISK: "KVKK risk",
    Category.DATA_TRANSFER: "Data transfer",
    Category.HARDCODED_SECRET: "Hardcoded secret",
}


def _money(value: float | None, currency: Currency = Currency.USD) -> str:
    if value is None:
        return "—"
    symbol = "$" if currency == Currency.USD else "₺"
    return f"{symbol}{value:,.2f}"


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
) -> str | None:
    findings = list(findings)

    if json_output:
        payload = {
            "region": region,
            "summary": _summary(findings),
            "findings": [_finding_to_dict(f) for f in findings],
        }
        text = json.dumps(payload, indent=2, ensure_ascii=False)
        if console is not None:
            console.print_json(text)
        return text

    console = console or Console()
    _render_summary(console, findings, region)
    if findings:
        _render_cost_findings(console, findings)
        _render_kvkk_findings(console, findings)
        _render_quick_fixes(console, findings)
    else:
        console.print("[green]No cost waste or compliance risks detected.[/green]")
    return None


def _summary(findings: list[Finding]) -> dict:
    by_severity: dict[str, int] = {}
    total_savings = 0.0
    has_savings = False
    for f in findings:
        by_severity[f.severity.value] = by_severity.get(f.severity.value, 0) + 1
        s = f.estimated_monthly_savings
        if s is not None:
            total_savings += s
            has_savings = True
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
            f"Estimated recoverable spend: [bold green]${savings:,.2f}/mo[/bold green]"
        )
    console.print(Panel("\n".join(lines), title=header, border_style="cyan"))


def _render_cost_findings(console: Console, findings: list[Finding]) -> None:
    rows = [
        f
        for f in findings
        if f.category in (Category.OVER_PROVISIONING, Category.NETWORKING, Category.STORAGE)
    ]
    if not rows:
        return
    table = Table(title="Mevcut vs. Optimize (aylık)", title_style="bold", show_lines=False)
    table.add_column("Dosya", style="dim", overflow="fold")
    table.add_column("Kaynak")
    table.add_column("Kategori")
    table.add_column("Mevcut", justify="right")
    table.add_column("Optimize", justify="right")
    table.add_column("Tasarruf", justify="right", style="green")
    table.add_column("Öneri", overflow="fold")

    for f in rows:
        table.add_row(
            _fmt_location(f),
            f.resource_name or "—",
            CATEGORY_LABEL.get(f.category, f.category.value),
            _money(f.current_monthly_cost, f.current_currency),
            _money(f.optimized_monthly_cost, f.current_currency),
            _money(f.estimated_monthly_savings, f.current_currency),
            f.recommendation or "—",
        )
    console.print(table)


def _render_kvkk_findings(console: Console, findings: list[Finding]) -> None:
    rows = [f for f in findings if f.category == Category.KVKK_RISK]
    if not rows:
        return
    table = Table(title="KVKK & Uyumluluk Riskleri", title_style="bold", show_lines=False)
    table.add_column("Önem")
    table.add_column("Dosya", style="dim", overflow="fold")
    table.add_column("Açıklama", overflow="fold")
    table.add_column("Öneri", overflow="fold")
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
    table = Table(title="Hızlı Yama (Quick-Fix)", title_style="bold", show_lines=False)
    table.add_column("Başlık")
    table.add_column("Dosya", style="dim", overflow="fold")
    table.add_column("Öneri", overflow="fold")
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
        "recommendation": f.recommendation,
        "meta": f.meta,
    }

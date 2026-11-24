"""Typer CLI — the user-facing entry point.

    optimizemycosts scan .          # local scan + report
    optimizemycosts scan . --region eu-central-1 --profile prod
    optimizemycosts scan . --json   # CI-friendly output
    optimizemycosts llm             # interactive LLM token savings simulation
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import IntPrompt
from rich.table import Table

from optimizemycosts import __version__
from optimizemycosts.config import DEFAULT_REGION
from optimizemycosts.enrich import enrich_findings
from optimizemycosts.models import Category, Finding
from optimizemycosts.pricing.aws import AWSPricing, PublicCatalogPricing
from optimizemycosts.pricing.llm import (
    DEFAULT_INPUT_TOKENS,
    DEFAULT_OUTPUT_TOKENS,
    MODEL_PRICING,
    REFERENCE_PRICE_CHECKED_AT,
    estimate_llm_monthly_cost,
)
from optimizemycosts.report.terminal import (
    render_report,
    render_csv,
    render_markdown,
    render_sarif,
)
from optimizemycosts.scanner import (
    CodeScanner,
    DockerScanner,
    TerraformPlanScanner,
    TerraformScanner,
)

app = typer.Typer(
    name="optimizemycosts",
    help="Local, zero-trust cloud cost & AI risk scanner.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()

ALL_SCANNERS = {
    "terraform": TerraformScanner,
    "docker": DockerScanner,
    "code": CodeScanner,
}


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"optimizemycosts {__version__}")
        raise typer.Exit()


def _official_model_pricing_url(model: str) -> str | None:
    model = model.lower()
    if model.startswith(("gpt-", "o1", "o3", "o4", "o5")):
        return "https://openai.com/api/pricing/"
    if model.startswith("claude-"):
        return "https://www.anthropic.com/pricing"
    if model.startswith("gemini-"):
        return "https://ai.google.dev/gemini-api/docs/pricing"
    return None


def _display_plan_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return str(resolved.relative_to(Path.cwd()))
    except ValueError:
        return resolved.name


def _create_pricing(
    source: Literal["api", "public", "none"],
    region: str,
    profile: Optional[str],
) -> AWSPricing | PublicCatalogPricing | None:
    if source == "api":
        return AWSPricing(region=region, profile=profile)
    if source == "public":
        return PublicCatalogPricing(region=region)
    return None


def _pricing_query_warning(pricing: AWSPricing | PublicCatalogPricing) -> str:
    services = ", ".join(sorted(pricing.pricing_errors))
    if isinstance(pricing, PublicCatalogPricing):
        if "PublicCatalogRegion" in pricing.pricing_errors:
            return (
                f"The public AWS price catalog does not include {pricing.region}; "
                "unknown prices remain unset."
            )
        if "PublicCatalogBundledFallback" in pricing.pricing_errors:
            snapshot = pricing.catalog_published_at or "unknown date"
            return (
                "The public AWS price catalog could not be refreshed; using the "
                f"bundled snapshot published {snapshot}. Unknown prices remain unset "
                "where no matching catalog entry is available."
            )
        if "PublicCatalogStaleCache" in pricing.pricing_errors:
            snapshot = pricing.catalog_published_at or "unknown date"
            return (
                "The public AWS price catalog could not be refreshed; using the "
                f"cached snapshot published {snapshot}. Unknown prices remain unset "
                "where no matching catalog entry is available."
            )
        return (
            "The public AWS price catalog could not be loaded; unknown prices remain "
            "unset."
        )
    return (
        f"Some AWS Price List queries failed ({services}). Unknown prices remain unset; "
        "check IAM permissions, network access, and AWS Pricing API availability."
    )


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show version and exit.",
    ),
) -> None:
    """OptimizeMyCosts — find cloud cost waste and privacy risks, locally."""
    pass


@app.command()
def scan(
    path: Path = typer.Argument(Path("."), help="Project directory to scan."),
    region: str = typer.Option(DEFAULT_REGION, "--region", "-r", help="AWS region for pricing."),
    profile: Optional[str] = typer.Option(None, "--profile", "-p", help="AWS profile for live pricing."),
    scanners: Optional[str] = typer.Option(
        None,
        "--scanners",
        "-s",
        help="Comma-separated subset: terraform,docker,code.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON instead of a rich report."),
    skip_pricing: bool = typer.Option(False, "--skip-pricing", help="Alias for --pricing-source none."),
    pricing_source: Literal["api", "public", "none"] = typer.Option(
        "api",
        "--pricing-source",
        help="Price source: authenticated AWS API, credential-free public catalog, or none.",
    ),
    output_format: Literal["terminal", "json", "markdown", "csv", "sarif"] = typer.Option(
        "terminal",
        "--format",
        help="Report format: terminal, json, markdown, csv, or sarif.",
    ),
    fail_on_cost_increase: Optional[float] = typer.Option(
        None,
        "--fail-on-cost-increase",
        help="Exit 1 when known monthly cost increases reach this USD threshold.",
    ),
) -> None:
    """Scan PATH for cost waste and privacy risks, then print a report."""
    if not path.exists():
        typer.secho(f"Path not found: {path}", fg="red", err=True)
        raise typer.Exit(code=2)

    selected = list(ALL_SCANNERS.keys())
    if scanners:
        requested = [s.strip() for s in scanners.split(",") if s.strip()]
        invalid = [s for s in requested if s not in ALL_SCANNERS]
        if invalid:
            typer.secho(f"Unknown scanner(s): {invalid}", fg="red", err=True)
            raise typer.Exit(code=2)
        selected = requested

    # Run scanners (all local, nothing leaves the machine).
    findings: list[Finding] = []
    for name in selected:
        scanner_cls = ALL_SCANNERS[name]
        kwargs = {"region": region} if name == "terraform" else {}
        findings.extend(scanner_cls(**kwargs).scan(path if path.is_dir() else path.parent))

    # Enrich with live AWS pricing (dynamic, per the brief).
    pricing_used = False
    pricing_note = ""
    aws_pricing = None
    if not skip_pricing and pricing_source != "none" and any(
        f.category == Category.OVER_PROVISIONING and f.meta.get("instance_type")
        or (f.category == Category.NETWORKING and f.resource_type == "aws_nat_gateway")
        for f in findings
    ):
        aws_pricing = _create_pricing(pricing_source, region, profile)
        if aws_pricing is None:
            raise RuntimeError("Pricing source selection returned no provider.")
        pricing_used = enrich_findings(findings, aws_pricing)
        if not pricing_used:
            pricing_note = _pricing_query_warning(aws_pricing)
        elif aws_pricing.pricing_errors:
            pricing_note = _pricing_query_warning(aws_pricing)

    if not json_output and output_format == "terminal":
        typer.secho(
            "Scanned locally — no source code or .env left this machine.",
            fg="cyan",
        )
    pricing_checked_at = (
        aws_pricing.pricing_checked_at.isoformat()
        if aws_pricing and aws_pricing.pricing_checked_at
        else None
    )
    if output_format == "terminal" and not json_output:
        render_report(
            findings,
            console,
            region=region,
            json_output=False,
            pricing_checked_at=pricing_checked_at,
            pricing_source=getattr(aws_pricing, "source_name", None),
            catalog_published_at=getattr(aws_pricing, "catalog_published_at", None),
            pricing_note=pricing_note,
        )
    else:
        report_text = render_report(
            findings,
            console=None,
            region=region,
            json_output=True,
            pricing_checked_at=pricing_checked_at,
            pricing_source=getattr(aws_pricing, "source_name", None),
            catalog_published_at=getattr(aws_pricing, "catalog_published_at", None),
            pricing_note=pricing_note,
        )
        payload = json.loads(report_text or "{}")
        if output_format in {"json", "terminal"} or json_output:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        elif output_format == "markdown":
            typer.echo(render_markdown(payload), nl=False)
        elif output_format == "csv":
            typer.echo(render_csv(payload), nl=False)
        elif output_format == "sarif":
            typer.echo(render_sarif(payload), nl=False)

    critical = sum(1 for f in findings if f.severity.value == "critical")
    high = sum(1 for f in findings if f.severity.value == "high")
    if fail_on_cost_increase is not None:
        monthly_increase = sum(
            change
            for f in findings
            if (change := f.estimated_monthly_change) is not None
            and change > 0
        )
        if monthly_increase >= fail_on_cost_increase:
            raise typer.Exit(code=1)
    if high or critical:
        raise typer.Exit(code=1)


@app.command("scan-plan")
def scan_plan(
    plan_files: list[Path] = typer.Argument(
        ...,
        exists=True,
        file_okay=True,
        dir_okay=True,
        readable=True,
        help="Local plan JSON files or directories containing per-unit plan JSON files.",
    ),
    region: str = typer.Option(DEFAULT_REGION, "--region", "-r", help="AWS region for pricing."),
    profile: Optional[str] = typer.Option(None, "--profile", "-p", help="AWS profile for live pricing."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON instead of a rich report."),
    skip_pricing: bool = typer.Option(False, "--skip-pricing", help="Alias for --pricing-source none."),
    pricing_source: Literal["api", "public", "none"] = typer.Option(
        "api",
        "--pricing-source",
        help="Price source: authenticated AWS API, credential-free public catalog, or none.",
    ),
    output_format: Literal["terminal", "json", "markdown", "csv", "sarif"] = typer.Option(
        "terminal",
        "--format",
        help="Report format: terminal, json, markdown, csv, or sarif.",
    ),
    fail_on_cost_increase: Optional[float] = typer.Option(
        None,
        "--fail-on-cost-increase",
        help="Exit 1 when known monthly cost increases reach this USD threshold.",
    ),
) -> None:
    """Review local Terraform/Terragrunt plan JSON files without creating plans."""
    scanner = TerraformPlanScanner(region=region)
    try:
        findings = scanner.scan(plan_files)
    except ValueError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc

    aws_pricing = None
    pricing_note = ""
    if not skip_pricing and pricing_source != "none" and any(
        f.category == Category.COST_CHANGE
        or (
            f.category == Category.OVER_PROVISIONING
            and f.meta.get("instance_type")
        )
        for f in findings
    ):
        aws_pricing = _create_pricing(pricing_source, region, profile)
        if aws_pricing is None:
            raise RuntimeError("Pricing source selection returned no provider.")
        if aws_pricing.available():
            enrich_findings(findings, aws_pricing)
            if aws_pricing.pricing_errors:
                pricing_note = _pricing_query_warning(aws_pricing)
        else:
            pricing_note = (
                "AWS Pricing API unavailable. Check credentials, API permissions, and "
                "network access; unknown prices remain unset."
            )

    pricing_checked_at = (
        aws_pricing.pricing_checked_at.isoformat()
        if aws_pricing and aws_pricing.pricing_checked_at
        else None
    )
    if not json_output and output_format == "terminal":
        typer.secho(
            "Read local plan JSON only — no plan was generated or uploaded.",
            fg="cyan",
        )
    if output_format == "terminal" and not json_output:
        render_report(
            findings,
            console,
            region=region,
            json_output=False,
            pricing_checked_at=pricing_checked_at,
            pricing_source=getattr(aws_pricing, "source_name", None),
            catalog_published_at=getattr(aws_pricing, "catalog_published_at", None),
            unsupported_aws_resource_changes=scanner.unsupported_resource_changes,
            scan_mode="terraform-plan-json",
            pricing_note=pricing_note,
            plan_files=[_display_plan_path(path) for path in scanner.plan_files],
        )
    else:
        report_text = render_report(
            findings,
            console=None,
            region=region,
            json_output=True,
            pricing_checked_at=pricing_checked_at,
            pricing_source=getattr(aws_pricing, "source_name", None),
            catalog_published_at=getattr(aws_pricing, "catalog_published_at", None),
            unsupported_aws_resource_changes=scanner.unsupported_resource_changes,
            scan_mode="terraform-plan-json",
            pricing_note=pricing_note,
            plan_files=[_display_plan_path(path) for path in scanner.plan_files],
        )
        payload = json.loads(report_text or "{}")
        if output_format in {"json", "terminal"} or json_output:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        elif output_format == "markdown":
            typer.echo(render_markdown(payload), nl=False)
        elif output_format == "csv":
            typer.echo(render_csv(payload), nl=False)
        elif output_format == "sarif":
            typer.echo(render_sarif(payload), nl=False)

    if fail_on_cost_increase is not None:
        monthly_increase = sum(
            change
            for f in findings
            if (change := f.estimated_monthly_change) is not None
            and change > 0
        )
        if monthly_increase >= fail_on_cost_increase:
            raise typer.Exit(code=1)


@app.command()
def llm(
    model: str = typer.Option("gpt-4o", "--model", "-m", help="LLM model in use."),
    daily: Optional[int] = typer.Option(
        None, "--daily", "-d", help="Estimated daily requests (skip the prompt)."
    ),
    input_tokens: int = typer.Option(DEFAULT_INPUT_TOKENS, "--input-tokens", help="Avg input tokens/request."),
    output_tokens: int = typer.Option(DEFAULT_OUTPUT_TOKENS, "--output-tokens", help="Avg output tokens/request."),
) -> None:
    """Simulate monthly LLM API cost vs. a local quantized model."""
    if model.lower() not in MODEL_PRICING:
        pricing_url = _official_model_pricing_url(model)
        guidance = (
            f" Check official pricing: {pricing_url}"
            if pricing_url
            else " Check the model provider's official pricing page."
        )
        typer.secho(
            f"Unknown model '{model}'. No estimate was produced.{guidance} "
            f"Known models: {', '.join(sorted(MODEL_PRICING))}",
            fg="red",
            err=True,
        )
        raise typer.Exit(code=2)

    if (daily is not None and daily < 0) or input_tokens < 0 or output_tokens < 0:
        typer.secho(
            "Daily requests and token counts must be non-negative.",
            fg="red",
            err=True,
        )
        raise typer.Exit(code=2)

    if daily is None:
        daily = IntPrompt.ask(
            "[cyan]Estimated daily requests[/cyan]",
            default=100,
            console=console,
        )
        if daily < 0:
            typer.secho(
                "Daily requests must be non-negative.",
                fg="red",
                err=True,
            )
            raise typer.Exit(code=2)

    est = estimate_llm_monthly_cost(model, daily, input_tokens, output_tokens)
    if est is None:
        typer.secho("Could not estimate cost for this model.", fg="red", err=True)
        raise typer.Exit(code=2)

    table = Table(title=f"LLM Cost Simulation — {est.model}", title_style="bold")
    table.add_column("Scenario")
    table.add_column("Monthly Cost", justify="right")
    table.add_column("Note")
    table.add_row(
        f"Estimated API cost ({est.model})",
        f"${est.monthly_api_cost:,.2f}",
        "Based on bundled reference prices",
    )
    table.add_row(
        "Local model API cost",
        f"${est.local_monthly_cost:,.2f}",
        "Hardware, energy, and operations excluded",
    )
    if est.alternative_model and est.alternative_monthly_cost is not None:
        table.add_row(
            f"Cheaper API ({est.alternative_model})",
            f"${est.alternative_monthly_cost:,.2f}",
            "Hosted API; review data handling and processing location",
        )
    table.add_row(
        "[green]Estimated API cost difference[/green]",
        f"[bold green]${est.monthly_savings:,.2f}[/bold green]",
        "Local infrastructure cost is not deducted",
    )
    console.print(table)
    console.print(
        "[dim]Estimate uses request/token values and bundled reference prices. "
        f"Reference prices checked at: {REFERENCE_PRICE_CHECKED_AT.isoformat()}. "
        "Prices may change; local hardware and operations are excluded.[/dim]"
    )
    console.print(
        Panel(
            "A quantized local model (Phi-4-mini / Llama 4-bit GGUF) can keep prompts "
            "on local infrastructure. Privacy and compliance obligations depend on "
            "data, provider settings, and deployment; this estimate does not assess them.",
            border_style="green",
        )
    )

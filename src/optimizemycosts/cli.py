"""Typer CLI — the user-facing entry point.

    optimizemycosts scan .          # local scan + report
    optimizemycosts scan . --region eu-central-1 --profile prod
    optimizemycosts scan . --json   # CI-friendly output
    optimizemycosts llm             # interactive LLM token savings simulation
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import IntPrompt
from rich.table import Table

from optimizemycosts import __version__
from optimizemycosts.config import DEFAULT_REGION
from optimizemycosts.enrich import enrich_findings
from optimizemycosts.models import Category, Finding
from optimizemycosts.pricing.aws import AWSPricing
from optimizemycosts.pricing.llm import (
    DEFAULT_INPUT_TOKENS,
    DEFAULT_OUTPUT_TOKENS,
    MODEL_PRICING,
    estimate_llm_monthly_cost,
)
from optimizemycosts.report.terminal import render_report
from optimizemycosts.scanner import (
    CodeScanner,
    DockerScanner,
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
    """OptimizeMyCosts — find cloud cost waste and KVKK risk, locally."""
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
    skip_pricing: bool = typer.Option(False, "--skip-pricing", help="Do not query AWS Pricing API."),
) -> None:
    """Scan PATH for cost waste and KVKK risk, then print a report."""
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
    if not skip_pricing and any(
        f.category == Category.OVER_PROVISIONING and f.meta.get("instance_type")
        or (f.category == Category.NETWORKING and f.resource_type == "aws_nat_gateway")
        for f in findings
    ):
        aws_pricing = AWSPricing(region=region, profile=profile)
        pricing_used = enrich_findings(findings, aws_pricing)
        if not pricing_used:
            pricing_note = (
                "AWS Pricing API not reachable (no credentials/profile). "
                "Costs shown as qualitative; run with --profile <name> for live numbers."
            )

    if not json_output:
        typer.secho(
            "Scanned locally — no source code or .env left this machine.",
            fg="cyan",
        )
    render_report(findings, console, region=region, json_output=json_output)
    if not json_output and pricing_note:
        console.print(f"[dim]{pricing_note}[/dim]")

    critical = sum(1 for f in findings if f.severity.value == "critical")
    high = sum(1 for f in findings if f.severity.value == "high")
    if high or critical:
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
        typer.secho(
            f"Unknown model '{model}'. Known: {', '.join(sorted(MODEL_PRICING))}",
            fg="red",
            err=True,
        )
        raise typer.Exit(code=2)

    if daily is None:
        daily = IntPrompt.ask(
            "[cyan]Tahmini günlük istek sayısı[/cyan]",
            default=100,
            console=console,
        )
        if daily < 0:
            daily = 0

    est = estimate_llm_monthly_cost(model, daily, input_tokens, output_tokens)
    if est is None:
        typer.secho("Could not estimate cost for this model.", fg="red", err=True)
        raise typer.Exit(code=2)

    table = Table(title=f"LLM Maliyet Simülasyonu — {est.model}", title_style="bold")
    table.add_column("Senaryo")
    table.add_column("Aylık Maliyet", justify="right")
    table.add_column("Not")
    table.add_row(f"Şu anki ({est.model})", f"${est.monthly_api_cost:,.2f}", "API'ye gidiyor")
    table.add_row("Yerel kuantize model", f"${est.local_monthly_cost:,.2f}", "Lokal donanımda çalışır")
    if est.alternative_model and est.alternative_monthly_cost is not None:
        table.add_row(
            f"Daha ucuz API ({est.alternative_model})",
            f"${est.alternative_monthly_cost:,.2f}",
            "Hâlâ yurt dışı (KVKK dikkat)",
        )
    table.add_row(
        "[green]Tasarruf (yerel modele geçiş)[/green]",
        f"[bold green]${est.monthly_savings:,.2f}[/bold green]",
        "Aylık",
    )
    console.print(table)
    console.print(
        Panel(
            "Yerel kuantize model (Phi-4-mini / Llama 4-bit GGUF) kişisel veriyi "
            "makinadan dışarı çıkarmaz → KVKK riski sıfırlanır.",
            border_style="green",
        )
    )

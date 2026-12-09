"""Typer CLI — the user-facing entry point.

    optimizemycosts scan .          # local scan + report
    optimizemycosts scan . --region eu-central-1
    optimizemycosts scan . --json   # CI-friendly output
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from contextlib import nullcontext
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal, NoReturn, Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from optimizemycosts import __version__
from optimizemycosts.config import DEFAULT_REGION
from optimizemycosts.enrich import enrich_findings
from optimizemycosts.models import Category, Finding
from optimizemycosts.pricing.aws import AWSPricing, PublicCatalogPricing
from optimizemycosts.pricing.catalog_batch import estimate_catalog_batch, load_catalog_batch
from optimizemycosts.pricing.catalog_distribution import export_catalog, open_distributed_catalog
from optimizemycosts.pricing.catalog_oci import export_oci_catalog
from optimizemycosts.pricing.catalog_preload import preload_catalog
from optimizemycosts.pricing.catalog_prepare import prepare_oci_catalog
from optimizemycosts.pricing.distributed import (
    DEFAULT_DISTRIBUTED_CATALOG_URL,
    DistributedCatalogPricing,
    HybridCatalogPricing,
)
from optimizemycosts.pricing.model_audit import audit_usage_models, compare_audit_files
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError
from optimizemycosts.pricing.regional import RegionalCatalogPricing
from optimizemycosts.pricing.usage import estimate_catalog_scenario, load_usage
from optimizemycosts.report.terminal import (
    render_report,
    render_csv,
    render_markdown,
    render_sarif,
)
from optimizemycosts.scanner import (
    DockerScanner,
    TerraformPlanScanner,
    TerraformScanner,
)
from optimizemycosts.scanner.static_cost import estimate_root_module
from optimizemycosts.scanner.static_modules import load_module_source_map
from optimizemycosts.pricing.declarative import (
    load_categories,
    load_resource_specs,
    load_resource_specs_dir,
)
from optimizemycosts.scanner.declarative_plan import scenario_finding
from optimizemycosts.scanner.offer_inventory import (
    add_coverage_review_groups, inventory_plan, inventory_provider_schema, inventory_root_module,
)
from optimizemycosts.scanner.model_coverage import provider_version_from_lock_file, resource_model_coverage

app = typer.Typer(
    name="optimizemycosts",
    help="Local, zero-trust AWS cost estimator for Terraform and Terragrunt.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
catalog_app = typer.Typer(help="Inspect, verify, preload, and distribute AWS public Price List catalogs.")
app.add_typer(catalog_app, name="catalog")

ALL_SCANNERS = {
    "terraform": TerraformScanner,
    "docker": DockerScanner,
}


def _catalog_error(exc: OfferCatalogError) -> NoReturn:
    typer.secho(str(exc), fg="red", err=True)
    raise typer.Exit(code=2) from exc


@catalog_app.command("services")
def catalog_services(
    search: str = typer.Option("", "--search", help="Filter offer codes, case-insensitively."),
    offline: bool = typer.Option(False, "--offline", help="Use cached AWS indexes only."),
) -> None:
    """List AWS offer codes; availability does not imply a cost model."""
    catalog = OfferCatalog(offline=offline)
    try:
        index = catalog.services()
    except OfferCatalogError as exc:
        _catalog_error(exc)
    normalized_search = "".join(char for char in search.lower() if char.isalnum())
    offers = sorted(
        code for code in index["offers"] if normalized_search in code.lower()
    )
    typer.echo(json.dumps({
        "publication_date": index.get("publicationDate"),
        "offer_codes": offers,
        "count": len(offers),
        "warnings": catalog.warnings,
    }, indent=2))


@catalog_app.command("regions")
def catalog_regions(
    service: str = typer.Argument(..., help="Exact AWS offer code, for example AmazonQuickSight."),
    offline: bool = typer.Option(False, "--offline", help="Use cached AWS indexes only."),
) -> None:
    """List the locations published by AWS for an offer."""
    catalog = OfferCatalog(offline=offline)
    try:
        index = catalog.regions(service)
    except OfferCatalogError as exc:
        _catalog_error(exc)
    typer.echo(json.dumps({
        "offer_code": service,
        "publication_date": index.get("publicationDate"),
        "regions": sorted(index["regions"]),
        "warnings": catalog.warnings,
    }, indent=2))


@catalog_app.command("prices")
def catalog_prices(
    service: str = typer.Argument(..., help="Exact AWS offer code."),
    region: str = typer.Option(DEFAULT_REGION, "--region", "-r", help="AWS price-list location code."),
    sku: Optional[str] = typer.Option(None, "--sku", help="Exact AWS product SKU."),
    product_family: Optional[str] = typer.Option(None, "--product-family"),
    attribute: Optional[list[str]] = typer.Option(None, "--attribute", help="Exact product attribute, KEY=VALUE; repeatable."),
    limit: int = typer.Option(20, "--limit", min=1, max=100),
    offset: int = typer.Option(0, "--offset", min=0),
    offline: bool = typer.Option(False, "--offline", help="Use cached AWS indexes and offers only."),
    catalog_url: Optional[str] = typer.Option(
        None, "--catalog-url", envvar="OPTIMIZEMYCOSTS_CATALOG_URL",
        help="Read a distributed HTTP(S) or OCI catalog instead of AWS JSON.",
    ),
) -> None:
    """Show raw AWS product and price terms, not a monthly cost estimate."""
    attributes = {}
    for item in attribute or []:
        key, separator, value = item.partition("=")
        if not separator or not key or key in attributes:
            typer.secho("Each --attribute must be a unique KEY=VALUE.", fg="red", err=True)
            raise typer.Exit(code=2)
        attributes[key] = value
    try:
        catalog = (
            open_distributed_catalog(catalog_url, offline=offline)
            if catalog_url else OfferCatalog(offline=offline)
        )
        result = catalog.prices(
            service, region, sku=sku, product_family=product_family,
            attributes=attributes, limit=limit, offset=offset,
        )
    except OfferCatalogError as exc:
        _catalog_error(exc)
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@catalog_app.command("estimate")
def catalog_estimate(
    service: str = typer.Argument(..., help="Exact AWS offer code."),
    region: str = typer.Option(..., "--region", "-r", help="Exact AWS price-list location."),
    sku: str = typer.Option(..., "--sku", help="Exact product SKU from catalog prices."),
    quantity: str = typer.Option(..., "--quantity", help="Explicit quantity in the selected price unit."),
    unit: str = typer.Option(..., "--unit", help="Exact AWS price dimension unit."),
    tier_start: str = typer.Option(..., "--tier-start", help="Explicit usage already occupying the price tiers."),
    offline: bool = typer.Option(False, "--offline", help="Use cached AWS indexes and offers only."),
    catalog_url: Optional[str] = typer.Option(
        None, "--catalog-url", envvar="OPTIMIZEMYCOSTS_CATALOG_URL",
        help="Read a distributed HTTP(S) or OCI catalog instead of AWS JSON.",
    ),
) -> None:
    """Calculate an unverified, user-selected catalog component scenario."""
    try:
        selected_quantity = Decimal(quantity)
        selected_start = Decimal(tier_start)
    except InvalidOperation as exc:
        typer.secho("--quantity and --tier-start must be decimal numbers.", fg="red", err=True)
        raise typer.Exit(code=2) from exc
    try:
        catalog = (
            open_distributed_catalog(catalog_url, offline=offline)
            if catalog_url else OfferCatalog(offline=offline)
        )
        result = estimate_catalog_scenario(
            catalog, service, region, sku, selected_quantity, unit, selected_start
        )
    except (OfferCatalogError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@catalog_app.command("batch-estimate")
def catalog_batch_estimate(
    scenarios: Path = typer.Argument(..., help="JSON file of explicit catalog scenarios."),
    fetch: bool = typer.Option(False, "--fetch", help="Allow downloading missing or stale catalog data."),
    catalog_url: Optional[str] = typer.Option(
        None, "--catalog-url", envvar="OPTIMIZEMYCOSTS_CATALOG_URL",
        help="Use a distributed HTTP(S) or OCI catalog instead of the local AWS cache.",
    ),
) -> None:
    """Run explicit component scenarios across multiple services and locations."""
    try:
        data = load_catalog_batch(scenarios)
        catalog = (
            open_distributed_catalog(catalog_url, offline=not fetch)
            if catalog_url else OfferCatalog(offline=not fetch)
        )
        result = estimate_catalog_batch(catalog, data)
    except (OfferCatalogError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if result["counts"]["unresolved"] or result["catalog_warnings"]:
        raise typer.Exit(code=2)


@catalog_app.command("schema-candidates")
def catalog_schema_candidates(
    schema: Path = typer.Argument(..., help="Terraform providers schema -json output."),
) -> None:
    """Discover unverified offer candidates from an AWS provider schema, offline."""
    try:
        result = inventory_provider_schema(schema, OfferCatalog(offline=True))
        packaged_specs = Path(__file__).resolve().parent / "specs"
        specs_dir = packaged_specs if packaged_specs.is_dir() else Path(__file__).resolve().parent.parent.parent / "specs"
        coverage = resource_model_coverage(schema, specs_dir, None)
        add_coverage_review_groups(result, coverage)
    except OfferCatalogError as exc:
        _catalog_error(exc)
    except ValueError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@catalog_app.command("resource-coverage")
def catalog_resource_coverage(
    schema: Path = typer.Argument(..., help="Local Terraform providers schema -json output."),
    provider_version: Optional[str] = typer.Option(
        None, "--provider-version", help="AWS provider version recorded by the caller, if known.",
    ),
    lock_file: Optional[Path] = typer.Option(
        None, "--lock-file",
        help=".terraform.lock.hcl pinning the AWS provider; verifies the provider version.",
    ),
) -> None:
    """Inventory AWS provider resources and current partial or unverified model support, offline."""
    packaged_specs = Path(__file__).resolve().parent / "specs"
    specs_dir = packaged_specs if packaged_specs.is_dir() else Path(__file__).resolve().parent.parent.parent / "specs"
    try:
        source = None
        if lock_file is not None:
            locked = provider_version_from_lock_file(lock_file)
            if provider_version is not None and provider_version != locked:
                raise ValueError(
                    f"--provider-version {provider_version} does not match the lock file version {locked}."
                )
            provider_version, source = locked, "lock-file"
        result = resource_model_coverage(
            schema, specs_dir, provider_version, provider_version_source=source,
            pricing=PublicCatalogPricing(offline=True),
        )
    except (OfferCatalogError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@catalog_app.command("audit-models")
def catalog_audit_models(
    resource: Optional[list[str]] = typer.Option(None, "--resource", help="Terraform resource type; repeatable."),
    all_resources: bool = typer.Option(False, "--all-resources", help="Select all existing usage models."),
    region: Optional[list[str]] = typer.Option(None, "--region", "-r", help="AWS location; repeatable."),
    all_regions: bool = typer.Option(False, "--all-regions", help="Select locations in each cached offer index."),
) -> None:
    """Check existing usage-rule catalog compatibility only; not resource-model validation."""
    if bool(resource) == all_resources or bool(region) == all_regions:
        typer.secho(
            "Select --resource or --all-resources, and --region or --all-regions.",
            fg="red", err=True,
        )
        raise typer.Exit(code=2)
    try:
        result = audit_usage_models(
            OfferCatalog(offline=True), None if all_resources else resource,
            None if all_regions else region,
        )
    except ValueError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if result["counts"]["incompatible"] or result["counts"]["unavailable"] or result["catalog_warnings"]:
        raise typer.Exit(code=2)


@catalog_app.command("compare-model-audits")
def catalog_compare_model_audits(
    baseline: Path = typer.Argument(..., help="Previously saved audit-models JSON."),
    current: Path = typer.Argument(..., help="Current audit-models JSON."),
) -> None:
    """Compare offline audit snapshots; never promote rules or recommendations."""
    try:
        result = compare_audit_files(baseline, current)
    except ValueError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if result["requires_review"]:
        raise typer.Exit(code=2)


@catalog_app.command("preload")
def catalog_preload(
    service: Optional[list[str]] = typer.Option(None, "--service", help="AWS offer code; repeatable."),
    all_services: bool = typer.Option(False, "--all-services", help="Select every published offer code."),
    region: Optional[list[str]] = typer.Option(None, "--region", "-r", help="AWS location; repeatable."),
    all_regions: bool = typer.Option(False, "--all-regions", help="Select all locations listed for each offer."),
    max_offer_gib: int = typer.Option(
        2, "--max-offer-gib", min=1, help="Maximum uncompressed download per offer, in GiB."
    ),
    workers: int = typer.Option(1, "--workers", min=1, max=8, help="Maximum concurrent regional offers."),
) -> None:
    """Download selected public AWS offers into the offline SQLite cache."""
    _validate_catalog_selection(service, all_services, region, all_regions)
    catalog = OfferCatalog(retries=2, request_delay=0.1, max_offer_bytes=max_offer_gib * 1024**3)
    try:
        result = preload_catalog(
            catalog, None if all_services else service, None if all_regions else region,
            progress=_catalog_progress, workers=workers,
        )
    except OfferCatalogError as exc:
        _catalog_error(exc)
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if result["counts"]["error"] or result["counts"]["not_listed"]:
        raise typer.Exit(code=2)


def _validate_catalog_selection(
    service: list[str] | None, all_services: bool, region: list[str] | None, all_regions: bool,
) -> None:
    if bool(service) == all_services or bool(region) == all_regions:
        typer.secho(
            "Select --service or --all-services, and --region or --all-regions.",
            fg="red", err=True,
        )
        raise typer.Exit(code=2)


def _catalog_progress(row: dict[str, str]) -> None:
    location = f"/{row['region']}" if "region" in row else ""
    typer.echo(f"{row['offer_code']}{location}: {row['status']}", err=True)


@catalog_app.command("prepare-oci")
def catalog_prepare_oci(
    output: Path = typer.Argument(..., help="Local OCI layout directory."),
    service: Optional[list[str]] = typer.Option(None, "--service", help="AWS offer code; repeatable."),
    all_services: bool = typer.Option(False, "--all-services", help="Select every published offer code."),
    region: Optional[list[str]] = typer.Option(None, "--region", "-r", help="AWS location; repeatable."),
    all_regions: bool = typer.Option(False, "--all-regions", help="Select all locations listed for each offer."),
    max_offer_gib: int = typer.Option(2, "--max-offer-gib", min=1, help="Maximum download per offer, in GiB."),
    workers: int = typer.Option(1, "--workers", min=1, max=8, help="Maximum concurrent regional offers."),
) -> None:
    """Refresh AWS offers and prepare an OCI layout only after successful downloads."""
    _validate_catalog_selection(service, all_services, region, all_regions)
    catalog = OfferCatalog(retries=2, request_delay=0.1, max_offer_bytes=max_offer_gib * 1024**3)
    try:
        result = prepare_oci_catalog(
            catalog, output, None if all_services else service, None if all_regions else region,
            progress=_catalog_progress, workers=workers,
        )
    except OfferCatalogError as exc:
        _catalog_error(exc)
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if result["oci"] is None:
        raise typer.Exit(code=2)


@catalog_app.command("export")
def catalog_export(
    output: Path = typer.Argument(..., help="Local catalog distribution directory."),
) -> None:
    """Export already cached SQLite offers for local distribution."""
    try:
        result = export_catalog(OfferCatalog(offline=True), output)
    except OfferCatalogError as exc:
        _catalog_error(exc)
    typer.echo(json.dumps(result, indent=2))


@catalog_app.command("export-oci")
def catalog_export_oci(
    source: Path = typer.Argument(..., help="Existing catalog export directory."),
    output: Path = typer.Argument(..., help="Local OCI image layout directory."),
) -> None:
    """Package exported SQLite shards as a local OCI image layout."""
    try:
        result = export_oci_catalog(source, output)
    except OfferCatalogError as exc:
        _catalog_error(exc)
    typer.echo(json.dumps(result, indent=2))


@catalog_app.command("inventory")
def catalog_inventory(
    path: Path = typer.Argument(Path("."), help="Terraform root module directory or plan JSON with --plan."),
    region: str = typer.Option(DEFAULT_REGION, "--region", "-r", help="Assumed AWS location."),
    plan: bool = typer.Option(False, "--plan", help="Read Terraform/Terragrunt plan JSON instead of HCL."),
    fetch: bool = typer.Option(False, "--fetch", help="Download and index unambiguous candidates."),
    mapping: Optional[list[str]] = typer.Option(
        None, "--map", help="Override a resource mapping as aws_type=OfferCode; repeatable."
    ),
    offline: bool = typer.Option(False, "--offline", help="Use cached AWS indexes and offers only."),
) -> None:
    """Find offer candidates; candidates are not cost models."""
    if not (path.is_file() if plan else path.is_dir()):
        typer.secho(f"Input not found or wrong type: {path}", fg="red", err=True)
        raise typer.Exit(code=2)
    mappings = {}
    for item in mapping or []:
        key, separator, value = item.partition("=")
        if not separator or not key or not value or key in mappings:
            typer.secho("Each --map must be a unique aws_type=OfferCode.", fg="red", err=True)
            raise typer.Exit(code=2)
        mappings[key] = value
    catalog = OfferCatalog(offline=offline)
    try:
        if plan:
            result = inventory_plan(path, catalog, region, mappings, fetch=fetch)
        else:
            result = inventory_root_module(path, catalog, region, mappings, fetch=fetch)
    except OfferCatalogError as exc:
        _catalog_error(exc)
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if any(offer["status"] == "error" for offer in result["offers"]):
        raise typer.Exit(code=2)


@app.command("estimate")
def estimate(
    path: Path = typer.Argument(Path("."), help="Terraform root or local Terragrunt unit/directory."),
    region: Optional[str] = typer.Option(
        None, "--region", "-r",
        help=(
            "AWS region assumed where the code sets none; also applied to provider regions that cannot be "
            "resolved. Without it, AWS_REGION or AWS_DEFAULT_REGION is used, as Terraform does, then the default."
        ),
    ),
    offline: bool = typer.Option(False, "--offline", help="Never access the network or prompt; use bundled and cached catalogs only."),
    fetch: bool = typer.Option(
        False, "--fetch",
        help="Allow downloading missing public price shards from the OCI catalog without prompting.",
    ),
    assume_os: Optional[Literal["linux", "none"]] = typer.Option(
        None, "--assume-os",
        help=(
            "Operating system assumed for EC2 instances; the AMI does not reveal it. 'linux' (the default) "
            "prices them as Linux and every report states the assumption; 'none' leaves them unknown."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
    pricing_source: Literal["public", "aws-regional", "distributed"] = typer.Option(
        "public", "--pricing-source",
        help="Bundled catalog, AWS regional offers, or distributed SQLite shards.",
    ),
    catalog_url: Optional[str] = typer.Option(
        None, "--catalog-url", envvar="OPTIMIZEMYCOSTS_CATALOG_URL",
        help="HTTP(S) or OCI URL for the distributed catalog.",
    ),
    usage_file: Optional[Path] = typer.Option(
        None, "--usage-file", help="JSON file with explicit per-resource usage scenarios."
    ),
    usage_profile: Optional[Literal["small", "medium", "large"]] = typer.Option(
        None, "--usage-profile", help="Illustrative usage scenario; not measured usage."
    ),
    specs_file: Optional[Path] = typer.Option(
        None, "--specs-file", help="YAML file with user-defined catalog component scenarios."
    ),
    specs_dir: Optional[Path] = typer.Option(
        None, "--specs-dir", help="Directory of YAML spec files; merged with --specs-file when both are given."
    ),
    use_builtin_specs: bool = typer.Option(
        False, "--specs", help="Use the built-in declarative YAML specs directory (specs/)."
    ),
    compare_region: Optional[list[str]] = typer.Option(
        None, "--compare-region", help="Compare supported components in this region; repeatable."
    ),
    module_source_map: Optional[Path] = typer.Option(
        None, "--module-source-map", help="JSON mapping exact remote module sources to local directories."
    ),
    show_all: bool = typer.Option(
        False, "--all", help="Include not-created (count = 0) resources in the terminal table."
    ),
) -> None:
    """Estimate selected components from local Terraform or Terragrunt code."""
    if not path.is_dir():
        typer.secho(f"Directory not found: {path}", fg="red", err=True)
        raise typer.Exit(code=2)
    if offline and fetch:
        typer.secho("Cannot combine --offline with --fetch.", fg="red", err=True)
        raise typer.Exit(code=2)
    region, region_source = _assumed_region(region)
    spinner = (
        console.status("[cyan]Scanning Terraform/Terragrunt resources...[/cyan]", spinner="dots")
        if not json_output and console.is_terminal
        else None
    )
    confirm_fetch = _interactive_fetch_prompt(
        enabled=not offline and not fetch and not json_output,
        on_pause=spinner.stop if spinner is not None else None,
        on_resume=spinner.start if spinner is not None else None,
    )
    pricing = _create_pricing(
        pricing_source, region, offline, catalog_url, assume_os,
        allow_fetch=fetch, confirm_fetch=confirm_fetch,
    )
    if pricing is None:
        raise RuntimeError("Pricing source selection returned no provider.")
    if not pricing.available():
        typer.secho(_pricing_query_warning(pricing), fg="red", err=True)
        raise typer.Exit(code=2)
    try:
        usage = load_usage(usage_file) if usage_file is not None else None
        resource_specs: dict | None = None
        zero_cost_categories = None
        effective_specs_dir = specs_dir
        if effective_specs_dir is None and use_builtin_specs:
            packaged_specs = Path(__file__).resolve().parent / "specs"
            effective_specs_dir = (
                packaged_specs if packaged_specs.is_dir()
                else Path(__file__).resolve().parent.parent.parent / "specs"
            )
        if specs_file is not None or effective_specs_dir is not None:
            resource_specs = {}
            if effective_specs_dir is not None:
                resource_specs.update(load_resource_specs_dir(effective_specs_dir))
                categories_path = effective_specs_dir / "_categories.yaml"
                if categories_path.is_file():
                    zero_cost_categories = load_categories(categories_path)
            if specs_file is not None:
                file_specs = load_resource_specs(specs_file)
                duplicate = set(resource_specs) & set(file_specs)
                if duplicate:
                    raise ValueError(
                        f"--specs-file defines resource type(s) already in --specs-dir: "
                        + ", ".join(sorted(duplicate))
                    )
                resource_specs.update(file_specs)
        usage_catalog = None
        if usage is not None or usage_profile is not None or resource_specs is not None:
            if isinstance(pricing, DistributedCatalogPricing):
                usage_catalog = pricing.distribution
            elif isinstance(pricing, RegionalCatalogPricing):
                usage_catalog = OfferCatalog(cache_dir=pricing.cache_path.parent.parent, offline=offline)
            else:
                raise ValueError("--usage-file, --usage-profile or --specs/--specs-file/--specs-dir requires --pricing-source aws-regional or distributed.")
        status_ctx = spinner if spinner is not None else nullcontext()
        with status_ctx:
            result = estimate_root_module(
                path, pricing, usage=usage, usage_catalog=usage_catalog,
                resource_specs=resource_specs, zero_cost_categories=zero_cost_categories,
                compare_regions=tuple(compare_region or ()),
                source_map=load_module_source_map(module_source_map) if module_source_map is not None else None,
                assume_unresolved_region=region_source == "cli", assumed_region_source=region_source,
                usage_profile=usage_profile,
            )
    except (ValueError, OfferCatalogError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    result["pricing_note"] = (
        _pricing_query_warning(pricing)
        if pricing.pricing_errors or getattr(pricing, "fetch_required", None)
        else ""
    )
    if json_output:
        typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
        return
    table = Table(title="Static Terraform/Terragrunt component estimates (partial)", show_lines=True)
    table.add_column("Resource")
    table.add_column("USD/month", justify="right")
    table.add_column("Status")
    table.add_column("Limitations")
    for resource in result["resources"]:
        if not show_all and resource["status"] == "not-created":
            continue
        amount = resource["monthly_usd"]
        reason = Text(resource["reason"])
        profile = resource.get("usage_profile")
        if profile:
            if profile["status"] == "scenario":
                quantities = ", ".join(f"{key}={value}" for key, value in profile["quantities"].items())
                reason.append(
                    f"\nIllustrative {profile['profile']} profile: ${profile['monthly_usd']:.2f}/month "
                    f"({quantities}). {profile['reason']}"
                )
                for warning in profile["warnings"]:
                    reason.append(f"\n{warning}")
            else:
                reason.append(f"\n{profile['profile']} profile unavailable: {profile['reason']}")
        if "documentation_url" in resource:
            reason.append("\nAWS documentation", style=f"link {resource['documentation_url']}")
        for recommendation in resource.get("recommendations", []):
            alternative = recommendation["alternative_monthly_usd"]
            savings = recommendation.get("monthly_savings_usd")
            label = {"conditional": "If applicable", "configuration": "Consider"}.get(
                recommendation.get("kind", "price"), "Alternative",
            )
            price_text = (
                f"${alternative:.2f}/month (saves ${savings:.2f})" if alternative is not None and savings
                else f"${alternative:.2f}/month" if alternative is not None
                else "saving depends on usage"
            )
            reason.append(f"\n{label} {recommendation['alternative']}: {price_text}. ", style="green")
            reason.append(recommendation.get("message", "") + " ")
            if recommendation.get("evidence"):
                reason.append(f"Why: {recommendation['evidence']}. ")
            reason.append(recommendation.get("limitations", ""), style="dim")
        for comparison in resource.get("region_comparisons", []):
            region_amount = comparison["monthly_usd"]
            if region_amount is None:
                reason.append(f"\n{comparison['region']}: unknown ({comparison['reason']})")
            else:
                reason.append(
                    f"\n{comparison['region']}: ${region_amount:.2f}/month "
                    f"({comparison['difference_usd']:+.2f} USD). {comparison['reason']}"
                )
        category = resource.get("unknown_category") if resource["status"] == "unknown" else None
        status_label = category if category in {"usage-based", "remote-module"} else resource["status"]
        table.add_row(
            resource["address"], f"${amount:.2f}" if amount is not None else status_label,
            status_label, reason
        )
    console.print(table)
    completeness = result["cost_completeness"]
    counts = completeness["counts"]
    breakdown = completeness.get("unknown_breakdown") or {}
    unknown_parts = [
        f"{breakdown[key]} {label}"
        for key, label in (
            ("usage_based", "usage-based"),
            ("remote_modules", "remote modules"),
            ("unresolved", "unresolved"),
            ("unsupported", "unsupported"),
        )
        if breakdown.get(key)
    ]
    unknown_detail = f" ({', '.join(unknown_parts)})" if unknown_parts else ""
    not_created_count = counts.get("not_created", 0)
    not_created_detail = (
        f"  ·  not created {not_created_count}"
        + ("" if show_all else " (hidden; use --all to show)")
        if not_created_count
        else ""
    )
    console.print(
        f"Known subtotal (modeled components only): ${completeness['known_subtotal_monthly_usd']:,.2f}/month  ·  "
        f"priced {counts['priced']}  ·  no direct charge {counts['no_direct_charge']}  ·  "
        f"unknown {counts['unknown']}{unknown_detail}{not_created_detail}"
    )
    summary = result.get("recommendation_summary") or {}
    if summary.get("count"):
        console.print(
            f"[green]Recommendations: {summary['count']}  ·  price-based savings up to "
            f"${summary['price_monthly_savings_usd']:,.2f}/month  ·  conditional savings up to "
            f"${summary['conditional_monthly_savings_usd']:,.2f}/month  ·  "
            f"{summary['configuration_count']} usage-dependent[/green]"
        )
    pricing_note = result["pricing_note"]
    fetch_hint_prominent = bool(pricing_note and "--fetch" in pricing_note)
    if fetch_hint_prominent:
        console.print(f"[bold yellow]Hint: {pricing_note}[/bold yellow]")
    notes = Text()
    def _add_note(line: str, style: str = "") -> None:
        if notes.plain:
            notes.append("\n")
        notes.append(line, style=style)

    for resource_type, names in completeness.get("excluded_components", {}).items():
        _add_note(f"Not included for {resource_type}: {', '.join(names)}", "dim")
    for address in completeness.get("partial_resources", []):
        _add_note(f"Partial or scenario: {address}", "yellow")
    for assumption in completeness.get("assumptions", []):
        _add_note(
            f"Assumption ({assumption['id']} = {assumption['value']}, {assumption['source']}, "
            f"{assumption['applies_to_resources']} resource(s)): {assumption['effect']}",
            "yellow",
        )
    if not completeness["is_complete"]:
        _add_note(completeness["notice"], "yellow")
    if "usage_profile" in result:
        _add_note(result["usage_profile"]["notice"], "yellow")
    for text in result["assumptions"] + result["warnings"]:
        _add_note(text, "yellow")
    pub_date = result["catalog_publication_date"]
    if pub_date:
        _add_note(f"Catalog publication date: {pub_date}", "dim")
    else:
        dates = sorted({
            r["catalog_pricing"]["catalog_publication_date"]
            for r in result["resources"]
            if r.get("catalog_pricing") and r["catalog_pricing"].get("catalog_publication_date")
        })
        if len(dates) > 1:
            _add_note(f"Catalog publication dates: {dates[0]} .. {dates[-1]}", "dim")
        else:
            _add_note("Catalog publication date: unknown", "dim")
    if pricing_note and not fetch_hint_prominent:
        _add_note(pricing_note, "yellow")
    if notes.plain:
        console.print(Panel(notes, title="Notes", title_align="left", border_style="dim"))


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


def _interactive_fetch_prompt(
    *,
    enabled: bool,
    on_pause: Callable[[], None] | None = None,
    on_resume: Callable[[], None] | None = None,
) -> Callable[[str, str], bool] | None:
    if not enabled or not (sys.stdin.isatty() and sys.stderr.isatty()):
        return None
    approve_all = False

    def confirm(service: str, location: str) -> bool:
        nonlocal approve_all
        if approve_all:
            return True
        if on_pause is not None:
            on_pause()
        try:
            typer.echo(
                f"Price data for {service}/{location} is not in the local cache. "
                "Download this public price shard from the OCI catalog? "
                "(No code or config is sent) [y/N/a]: ",
                err=True,
                nl=False,
            )
            answer = sys.stdin.readline().strip().lower()
        finally:
            if on_resume is not None:
                on_resume()
        if answer in {"a", "all"}:
            approve_all = True
            return True
        return answer in {"y", "yes"}

    return confirm


def _create_pricing(
    source: Literal["public", "aws-regional", "distributed", "none"],
    region: str,
    offline: bool = False,
    catalog_url: Optional[str] = None,
    assume_os: Optional[str] = None,
    *,
    allow_fetch: bool = False,
    confirm_fetch: Callable[[str, str], bool] | None = None,
) -> AWSPricing | PublicCatalogPricing | None:
    pricing = _build_pricing(
        source, region, offline, catalog_url,
        allow_fetch=allow_fetch, confirm_fetch=confirm_fetch,
    )
    if pricing is not None and assume_os is not None:
        pricing.assume_operating_system(None if assume_os == "none" else assume_os)
    return pricing


def _build_pricing(
    source: Literal["public", "aws-regional", "distributed", "none"],
    region: str,
    offline: bool,
    catalog_url: Optional[str],
    *,
    allow_fetch: bool = False,
    confirm_fetch: Callable[[str, str], bool] | None = None,
) -> AWSPricing | PublicCatalogPricing | None:
    if source == "public":
        return HybridCatalogPricing(
            region=region,
            distributed_catalog_url=catalog_url or DEFAULT_DISTRIBUTED_CATALOG_URL,
            offline=offline,
            allow_fetch=allow_fetch,
            confirm_fetch=confirm_fetch,
        )
    if source == "aws-regional":
        return RegionalCatalogPricing(region=region, offline=offline)
    if source == "distributed":
        try:
            return DistributedCatalogPricing(
                catalog_url or DEFAULT_DISTRIBUTED_CATALOG_URL,
                region=region,
                offline=offline,
            )
        except OfferCatalogError as exc:
            _catalog_error(exc)
    return None


_REGION_CODE = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d+$")


def _assumed_region(explicit: str | None) -> tuple[str, str]:
    """(region, source): --region, then AWS_REGION / AWS_DEFAULT_REGION like Terraform, then the default."""
    if explicit is not None:
        return explicit, "cli"
    for variable in ("AWS_REGION", "AWS_DEFAULT_REGION"):
        value = os.environ.get(variable, "").strip()
        if _REGION_CODE.fullmatch(value):
            return value, "environment"
    return DEFAULT_REGION, "default"


def _pricing_query_warning(pricing: AWSPricing | PublicCatalogPricing) -> str:
    services = ", ".join(sorted(pricing.pricing_errors))
    if isinstance(pricing, DistributedCatalogPricing):
        return f"Distributed catalog warnings: {services}. Missing prices remain unknown."
    if isinstance(pricing, RegionalCatalogPricing):
        return (
            f"AWS regional catalog warnings: {services}. Missing prices remain unknown; "
            "stale or refresh-failed entries use the cached snapshot."
        )
    if isinstance(pricing, PublicCatalogPricing):
        if "PublicCatalogRegion" in pricing.pricing_errors:
            return (
                f"The bundled AWS price catalog does not include {pricing.region}. Re-run with "
                "--fetch to download from the OCI catalog, or use --pricing-source distributed / "
                "--pricing-source aws-regional."
            )
        distributed_errors = sorted(
            err for err in pricing.pricing_errors if err.startswith("DistributedCatalog")
        )
        if distributed_errors:
            return (
                f"OCI catalog fallback warnings: {', '.join(distributed_errors)}. "
                "Missing prices remain unknown."
            )
        fetch_required = sorted(getattr(pricing, "fetch_required", ()))
        if fetch_required:
            missing = ", ".join(f"{svc}/{loc}" for svc, loc in fetch_required)
            return (
                f"Skipped downloading uncached OCI price shards ({missing}) because network fetch "
                "is disabled by default. Re-run with --fetch (or approve interactively in a terminal) "
                "to download public price shards."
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


def _report_catalog_date(pricing: AWSPricing | None) -> str | None:
    if isinstance(pricing, RegionalCatalogPricing) and len(pricing.publication_dates) > 1:
        return None
    return getattr(pricing, "catalog_published_at", None)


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
    scanners: Optional[str] = typer.Option(
        None,
        "--scanners",
        "-s",
        help="Comma-separated subset: terraform,docker,code.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON instead of a rich report."),
    skip_pricing: bool = typer.Option(False, "--skip-pricing", help="Alias for --pricing-source none."),
    pricing_source: Literal["public", "aws-regional", "distributed", "none"] = typer.Option(
        "public",
        "--pricing-source",
        help="Price source: AWS API, bundled catalog, AWS regional offers, distributed shards, or none.",
    ),
    catalog_url: Optional[str] = typer.Option(
        None, "--catalog-url", envvar="OPTIMIZEMYCOSTS_CATALOG_URL",
        help="HTTP(S) or OCI URL for the distributed catalog.",
    ),
    offline: bool = typer.Option(
        False, "--offline", help="Never access the network or prompt; use bundled and cached catalogs only."
    ),
    fetch: bool = typer.Option(
        False, "--fetch",
        help="Allow downloading missing public price shards from the OCI catalog without prompting.",
    ),
    assume_os: Optional[Literal["linux", "none"]] = typer.Option(
        None, "--assume-os",
        help=(
            "Operating system assumed for EC2 instances; the AMI does not reveal it. 'linux' (the default) "
            "prices them as Linux and every report states the assumption; 'none' leaves them unknown."
        ),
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
    if offline and fetch:
        typer.secho("Cannot combine --offline with --fetch.", fg="red", err=True)
        raise typer.Exit(code=2)
    confirm_fetch = _interactive_fetch_prompt(
        enabled=not offline and not fetch and not json_output and output_format == "terminal",
    )
    distributed_pricing = (
        _create_pricing(
            pricing_source, region, offline, catalog_url, assume_os,
            allow_fetch=fetch, confirm_fetch=confirm_fetch,
        )
        if pricing_source == "distributed" and not skip_pricing else None
    )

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
        aws_pricing = distributed_pricing or _create_pricing(
            pricing_source, region, offline, catalog_url, assume_os,
            allow_fetch=fetch, confirm_fetch=confirm_fetch,
        )
        if aws_pricing is None:
            raise RuntimeError("Pricing source selection returned no provider.")
        pricing_used = enrich_findings(findings, aws_pricing)
        if not pricing_used or aws_pricing.pricing_errors or getattr(aws_pricing, "fetch_required", None):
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
            catalog_published_at=_report_catalog_date(aws_pricing),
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
            catalog_published_at=_report_catalog_date(aws_pricing),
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
    json_output: bool = typer.Option(False, "--json", help="Emit JSON instead of a rich report."),
    skip_pricing: bool = typer.Option(False, "--skip-pricing", help="Alias for --pricing-source none."),
    pricing_source: Literal["public", "aws-regional", "distributed", "none"] = typer.Option(
        "public",
        "--pricing-source",
        help="Price source: AWS API, bundled catalog, AWS regional offers, distributed shards, or none.",
    ),
    catalog_url: Optional[str] = typer.Option(
        None, "--catalog-url", envvar="OPTIMIZEMYCOSTS_CATALOG_URL",
        help="HTTP(S) or OCI URL for the distributed catalog.",
    ),
    offline: bool = typer.Option(
        False, "--offline", help="Never access the network or prompt; use bundled and cached catalogs only."
    ),
    fetch: bool = typer.Option(
        False, "--fetch",
        help="Allow downloading missing public price shards from the OCI catalog without prompting.",
    ),
    assume_os: Optional[Literal["linux", "none"]] = typer.Option(
        None, "--assume-os",
        help=(
            "Operating system assumed for EC2 instances; the AMI does not reveal it. 'linux' (the default) "
            "prices them as Linux and every report states the assumption; 'none' leaves them unknown."
        ),
    ),
    specs_file: Optional[Path] = typer.Option(
        None, "--specs-file", help="YAML file with user-defined catalog component scenarios."
    ),
    specs_dir: Optional[Path] = typer.Option(
        None, "--specs-dir", help="Directory of YAML spec files; merged with --specs-file when both are given."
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
    if offline and fetch:
        typer.secho("Cannot combine --offline with --fetch.", fg="red", err=True)
        raise typer.Exit(code=2)
    if (specs_file is not None or specs_dir is not None) and (
        skip_pricing or pricing_source not in {"aws-regional", "distributed"}
    ):
        typer.secho("--specs-file/--specs-dir requires --pricing-source aws-regional or distributed.", fg="red", err=True)
        raise typer.Exit(code=2)
    confirm_fetch = _interactive_fetch_prompt(
        enabled=not offline and not fetch and not json_output and output_format == "terminal",
    )
    plan_pricing = (
        _create_pricing(
            pricing_source, region, offline, catalog_url, assume_os,
            allow_fetch=fetch, confirm_fetch=confirm_fetch,
        )
        if not skip_pricing and (pricing_source == "distributed" or specs_file is not None or specs_dir is not None) else None
    )
    scanner = TerraformPlanScanner(region=region)
    try:
        specs: dict | None = None
        if specs_file is not None or specs_dir is not None:
            specs = {}
            if specs_dir is not None:
                specs.update(load_resource_specs_dir(specs_dir))
            if specs_file is not None:
                file_specs = load_resource_specs(specs_file)
                duplicate = set(specs) & set(file_specs)
                if duplicate:
                    raise ValueError(
                        f"--specs-file defines resource type(s) already in --specs-dir: "
                        + ", ".join(sorted(duplicate))
                    )
                specs.update(file_specs)
        scenario_handler = None
        if specs is not None:
            if isinstance(plan_pricing, DistributedCatalogPricing):
                scenario_catalog = plan_pricing.distribution
            elif isinstance(plan_pricing, RegionalCatalogPricing):
                scenario_catalog = OfferCatalog(cache_dir=plan_pricing.cache_path.parent.parent, offline=offline)
            else:
                raise ValueError("Declarative scenarios require a regional or distributed catalog.")

            def scenario_handler(resource_type, address, actions, data, file, resource_region):
                if resource_type not in specs:
                    return None
                return scenario_finding(
                    scenario_catalog, specs[resource_type].components, resource_type, address,
                    actions, data, file, resource_region, resource_spec=specs[resource_type],
                )

        findings = scanner.scan(plan_files, scenario_handler=scenario_handler)
    except (ValueError, OfferCatalogError) as exc:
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
        aws_pricing = plan_pricing or _create_pricing(
            pricing_source, region, offline, catalog_url, assume_os,
            allow_fetch=fetch, confirm_fetch=confirm_fetch,
        )
        if aws_pricing is None:
            raise RuntimeError("Pricing source selection returned no provider.")
        if aws_pricing.available():
            enrich_findings(findings, aws_pricing)
            if aws_pricing.pricing_errors or getattr(aws_pricing, "fetch_required", None):
                pricing_note = _pricing_query_warning(aws_pricing)
        else:
            pricing_note = (
                _pricing_query_warning(aws_pricing)
                if isinstance(aws_pricing, PublicCatalogPricing)
                else (
                    "AWS Pricing API unavailable. Check credentials, API permissions, and "
                    "network access; unknown prices remain unset."
                )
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
            catalog_published_at=_report_catalog_date(aws_pricing),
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
            catalog_published_at=_report_catalog_date(aws_pricing),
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
            and f.meta.get("pricing_support") != "manual-scenario"
            and change > 0
        )
        if monthly_increase >= fail_on_cost_increase:
            raise typer.Exit(code=1)

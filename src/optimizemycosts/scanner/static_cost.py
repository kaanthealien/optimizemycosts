"""Conservative estimates from local Terraform and Terragrunt configuration."""

from __future__ import annotations

import re
from pathlib import Path

from optimizemycosts.enrich import _monthly_plan_price, enrich_findings
from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.pricing.declarative import (
    ComponentSpec,
    ResourceSpec,
    ZeroCostCategories,
    estimate_components,
    evaluate_optimizations,
    validate_resource_configuration,
)
from optimizemycosts.pricing.service_availability import ATHENA_PYSPARK_V3_REGIONS, ATHENA_SPARK_DOC
from optimizemycosts.pricing.model_validation import EXCLUDED_COMPONENTS
from optimizemycosts.pricing.no_direct_charge import is_iam_no_direct_charge
from optimizemycosts.report.completeness import static_completeness
from optimizemycosts.pricing.offer_catalog import OfferCatalogError
from optimizemycosts.pricing.usage import (
    CatalogProductAmbiguous, CatalogProductNotFound,
    ManualCatalogScenario, ManualCatalogScenarios, ManualCatalogSelector, ManualCatalogSelectors,
    PriceCatalog, UsageSpec, _USAGE_FIELDS, estimate_catalog_scenario, estimate_catalog_scenarios,
    estimate_catalog_selector, estimate_usage,
)
from optimizemycosts.scanner.static_modules import _instances, _resolve, _resource_region, resolve_static_project
from optimizemycosts.scanner.terraform import TerraformPlanScanner, TerraformScanner, _iter_resources, _scalar


_INSTANCE_TYPE = re.compile(r"^[a-z0-9]+\.[a-z0-9]+$")
_REGION = re.compile(r"^[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+$")


def _region_comparisons(
    row: dict, resource_type: str, attributes: dict, count: int,
    regions: tuple[str, ...], pricing: PublicCatalogPricing,
    specs: dict[str, tuple[ComponentSpec, ...]] | None, catalog: PriceCatalog | None,
) -> list[dict]:
    comparisons = []
    for region in regions:
        if region == row["region"]:
            continue
        comparison = {"region": region, "monthly_usd": None, "difference_usd": None}
        try:
            if row["status"] == "manual-scenario" and specs and resource_type in specs and catalog:
                amount, quote, warnings = estimate_components(
                    catalog, region, attributes, count, specs[resource_type]
                )
                comparison["catalog_pricing"] = quote
                comparison["warnings"] = warnings
            elif row["status"] == "scenario" and resource_type == "aws_eks_cluster":
                quote = pricing.eks_standard_cluster_hourly_quote(region)
                if quote is None or quote.currency != "USD" or quote.unit != row["catalog_pricing"]["unit"]:
                    raise ValueError("No comparable EKS standard-support price is available.")
                amount = round(quote.amount * 730 * count, 2)
                comparison["catalog_pricing"] = {
                    "sku": quote.sku, "unit": quote.unit, "unit_price": quote.amount,
                    "quantity": 730 * count, "effective_date": quote.effective_date,
                    "catalog_publication_date": quote.catalog_publication_date,
                }
            elif row["status"] == "partial":
                values = {key: _scalar(value) for key, value in attributes.items()}
                amount, quote, quantity = _monthly_plan_price(pricing, resource_type, values, region)
                if (
                    amount is None or quote is None or quantity is None
                    or quote.currency != "USD"
                    or quote.unit != row["catalog_pricing"]["unit"]
                    or quantity * count != row["catalog_pricing"]["quantity"]
                ):
                    raise ValueError("No comparable catalog price is available.")
                amount = round(quote.amount * quantity * count, 2)
                comparison["catalog_pricing"] = {
                    "sku": quote.sku, "unit": quote.unit, "unit_price": quote.amount,
                    "quantity": quantity * count, "effective_date": quote.effective_date,
                    "catalog_publication_date": quote.catalog_publication_date,
                }
            else:
                raise ValueError("Region comparison is not supported for this scenario.")
            comparison["monthly_usd"] = amount
            comparison["difference_usd"] = round(amount - row["monthly_usd"], 2)
            comparison["reason"] = (
                "Only the same priced components are compared; availability, migration, data transfer, "
                "latency, compliance and other charges are not assessed."
            )
        except (ValueError, OfferCatalogError) as exc:
            comparison["reason"] = str(exc)
        comparisons.append(comparison)
    return comparisons


def _usage_region_comparisons(
    row: dict, resource_type: str, selected: UsageSpec, catalog: PriceCatalog,
    regions: tuple[str, ...], architecture: str | None = None,
) -> list[dict]:
    comparisons = []
    for region in regions:
        if region == row["region"]:
            continue
        comparison = {"region": region, "monthly_usd": None, "difference_usd": None}
        try:
            if isinstance(selected, (ManualCatalogScenarios, ManualCatalogSelectors)):
                quote = estimate_catalog_scenarios(catalog, region, selected)
                amount = quote["component_usd_rounded"]
            elif isinstance(selected, ManualCatalogSelector):
                quote = estimate_catalog_selector(catalog, region, selected)
                amount = quote["component_usd_rounded"]
            elif isinstance(selected, ManualCatalogScenario):
                quote = estimate_catalog_scenario(
                    catalog, selected.offer_code, region, selected.sku,
                    selected.quantity, selected.unit, selected.tier_start,
                )
                amount = quote["component_usd_rounded"]
            else:
                amount, quote, warnings = estimate_usage(
                    catalog, region, resource_type, selected, architecture=architecture
                )
                comparison["warnings"] = warnings
            comparison["catalog_pricing"] = quote
            comparison["monthly_usd"] = amount
            comparison["difference_usd"] = round(amount - row["monthly_usd"], 2)
            comparison["reason"] = (
                "Only the selected usage scenario is compared; shared tiers, migration, "
                "data transfer, latency, compliance and other charges are not assessed."
            )
        except (ValueError, OfferCatalogError) as exc:
            comparison["reason"] = str(exc)
        comparisons.append(comparison)
    return comparisons


def _static_resources(document: dict):
    for resource_type, name, attributes in _iter_resources(document):
        if "for_each" not in attributes:
            yield resource_type, name, attributes
            continue
        instances = _instances(attributes)
        if instances is None:
            yield resource_type, name, attributes
            continue
        for suffix, context in instances:
            resolved = _resolve(attributes, {}, {}, context)
            resolved.pop("for_each")
            yield resource_type, name + suffix, resolved


def estimate_root_module(
    root: Path, pricing: PublicCatalogPricing, *,
    usage: dict[str, UsageSpec] | None = None, usage_catalog: PriceCatalog | None = None,
    specs: dict[str, tuple[ComponentSpec, ...]] | None = None,
    resource_specs: dict[str, ResourceSpec] | None = None,
    zero_cost_categories: ZeroCostCategories | None = None,
    compare_regions: tuple[str, ...] = (),
    source_map: dict[str, Path] | None = None,
) -> dict:
    """Estimate selected components from statically resolved local configuration."""
    if resource_specs is not None and specs is None:
        specs = {k: v.components for k, v in resource_specs.items()}
    if any(not isinstance(region, str) or not _REGION.fullmatch(region) for region in compare_regions):
        raise ValueError("Comparison regions must be valid AWS region codes.")
    if len(set(compare_regions)) != len(compare_regions):
        raise ValueError("Comparison regions must be unique.")
    modules, resources, warnings = resolve_static_project(root, pricing.region, source_map=source_map)
    used_usage: set[str] = set()
    seen_addresses: set[str] = set()
    documents = [
        (path, document, module.prefix, module.providers)
        for module in modules for path, document in module.documents
    ]
    for path, document, prefix, providers in documents:
        for resource_type, name, attributes in _static_resources(document):
            if not resource_type.startswith("aws_"):
                continue
            resource_region, region_source, region_error = _resource_region(attributes, providers, pricing.region)
            address = (
                f"{prefix}.{resource_type}.{name}"
                if prefix and not prefix.endswith("::")
                else f"{prefix}{resource_type}.{name}"
            )
            if address in seen_addresses:
                raise ValueError(f"Duplicate Terraform resource address: {address}.")
            seen_addresses.add(address)
            row = {
                "address": address,
                "file": path.name,
                "region": resource_region,
                "region_source": region_source,
                "status": "unknown",
                "monthly_usd": None,
                "reason": "Resource type is not supported by static estimation.",
                "catalog_pricing": None,
            }
            count = _scalar(attributes.get("count", 1))
            if usage is not None and address in usage:
                used_usage.add(address)
                if type(count) is not int or count != 1 or "for_each" in attributes:
                    raise ValueError(f"{address}: usage requires one resource without for_each.")
                if region_error or resource_region is None:
                    raise ValueError(f"{address}: {region_error or 'Resource region cannot be resolved.'}")
                if usage_catalog is None:
                    raise ValueError("Usage scenarios require a regional or distributed catalog.")
                selected_usage = usage[address]
                if isinstance(selected_usage, (
                    ManualCatalogScenario, ManualCatalogScenarios,
                    ManualCatalogSelector, ManualCatalogSelectors,
                )):
                    if isinstance(selected_usage, (ManualCatalogScenarios, ManualCatalogSelectors)):
                        scenario = estimate_catalog_scenarios(usage_catalog, resource_region, selected_usage)
                    elif isinstance(selected_usage, ManualCatalogSelector):
                        scenario = estimate_catalog_selector(usage_catalog, resource_region, selected_usage)
                    else:
                        scenario = estimate_catalog_scenario(
                            usage_catalog, selected_usage.offer_code, resource_region, selected_usage.sku,
                            selected_usage.quantity, selected_usage.unit, selected_usage.tier_start,
                        )
                        scenario["period"] = "month"
                    row["status"] = "manual-scenario"
                    row["monthly_usd"] = scenario["component_usd_rounded"]
                    row["reason"] = (
                        "Manual catalog component scenario; resource applicability, billing period "
                        "and other charges are not verified."
                    )
                    row["catalog_pricing"] = scenario
                    for warning in scenario["warnings"]:
                        if warning not in warnings:
                            warnings.append(warning)
                    if compare_regions:
                        row["region_comparisons"] = _usage_region_comparisons(
                            row, resource_type, selected_usage, usage_catalog, compare_regions
                        )
                    resources.append(row)
                    continue
                architecture = None
                if resource_type == "aws_lambda_function":
                    architecture = _scalar(attributes.get("architectures"))
                    if architecture not in ("x86_64", "arm64"):
                        raise ValueError(f"{address}: a literal x86_64 or arm64 architecture is required.")
                elif resource_type == "aws_cloudwatch_log_group":
                    if _scalar(attributes.get("log_group_class")) != "STANDARD":
                        raise ValueError(f"{address}: explicit STANDARD log_group_class is required.")
                elif resource_type == "aws_apigatewayv2_api":
                    if _scalar(attributes.get("protocol_type")) != "HTTP":
                        raise ValueError(f"{address}: explicit HTTP protocol_type is required.")
                elif resource_type == "aws_sqs_queue":
                    fifo = _scalar(attributes.get("fifo_queue"))
                    if type(fifo) is not bool:
                        raise ValueError(f"{address}: explicit boolean fifo_queue is required.")
                    if not fifo and "monthly_fifo_request_units" in selected_usage:
                        raise ValueError(f"{address}: FIFO request units require a FIFO queue.")
                elif resource_type == "aws_dynamodb_table":
                    if _scalar(attributes.get("billing_mode")) != "PAY_PER_REQUEST" or _scalar(attributes.get("table_class")) != "STANDARD":
                        raise ValueError(f"{address}: explicit PAY_PER_REQUEST billing and STANDARD table class are required.")
                elif resource_type == "aws_sns_topic":
                    fifo = _scalar(attributes.get("fifo_topic"))
                    if type(fifo) is not bool:
                        raise ValueError(f"{address}: explicit boolean fifo_topic is required.")
                    if fifo and "monthly_standard_request_units" in selected_usage:
                        raise ValueError(f"{address}: Standard request units require a Standard topic.")
                    if not fifo and "monthly_fifo_publish_requests" in selected_usage:
                        raise ValueError(f"{address}: FIFO publish requests require a FIFO topic.")
                elif resource_type == "aws_athena_workgroup":
                    configuration = _scalar(attributes.get("configuration"))
                    engine = _scalar(configuration.get("engine_version")) if isinstance(configuration, dict) else None
                    version = _scalar(engine.get("selected_engine_version")) if isinstance(engine, dict) else None
                    expected = (
                        "PySpark engine version 3" if "monthly_spark_billable_dpu_hours" in selected_usage
                        else "Athena engine version 3"
                    )
                    if (
                        "dynamic" in attributes or not isinstance(configuration, dict)
                        or "dynamic" in configuration or not isinstance(engine, dict)
                        or version != expected
                        or len(selected_usage) != 1
                    ):
                        raise ValueError(f"{address}: one usage field matching explicit {expected} configuration is required.")
                    if (
                        "monthly_spark_billable_dpu_hours" in selected_usage
                        and resource_region not in ATHENA_PYSPARK_V3_REGIONS
                    ):
                        # The configuration cannot exist here, so a catalog price would describe nothing.
                        row["reason"] = (
                            f"PySpark engine version 3 is not documented as available in {resource_region}; "
                            f"no price is derived. Source: {ATHENA_SPARK_DOC}"
                        )
                        resources.append(row)
                        continue
                elif resource_type == "aws_kinesis_stream":
                    mode = _scalar(attributes.get("stream_mode_details"))
                    shard_count = _scalar(attributes.get("shard_count"))
                    if (
                        "dynamic" in attributes or not isinstance(mode, dict)
                        or _scalar(mode.get("stream_mode")) != "PROVISIONED"
                        or type(shard_count) is not int or shard_count < 1
                    ):
                        raise ValueError(f"{address}: explicit PROVISIONED stream mode and positive shard_count are required.")
                try:
                    amount, quote, catalog_warnings = estimate_usage(
                        usage_catalog, resource_region, resource_type, selected_usage, architecture=architecture
                    )
                except (CatalogProductNotFound, CatalogProductAmbiguous) as exc:
                    # A missing catalog product is not a configuration error and not a zero price.
                    row["reason"] = (
                        f"No unique catalog price for this usage rule in {resource_region}: {exc} "
                        "The cost is unknown, not zero. Run `catalog audit-models` for the root cause."
                    )
                    resources.append(row)
                    continue
                row["status"] = "scenario"
                row["monthly_usd"] = amount
                row["reason"] = (
                    "Standalone usage scenario for the supplied components only; shared account tiers, "
                    "other free allowances, discounts and all other charges are excluded. "
                    "Catalog tiers can include free allowances."
                )
                row["catalog_pricing"] = quote
                for warning in catalog_warnings:
                    if warning not in warnings:
                        warnings.append(warning)
                if compare_regions:
                    row["region_comparisons"] = _usage_region_comparisons(
                        row, resource_type, selected_usage, usage_catalog, compare_regions, architecture
                    )
                resources.append(row)
                continue
            if "for_each" in attributes or type(count) is not int or count < 0:
                row["reason"] = "Resource count or for_each cannot be resolved."
            elif region_error or resource_region is None:
                row["reason"] = region_error or "Resource region cannot be resolved."
            elif count == 0:
                row["status"] = "not-created"
                row["monthly_usd"] = 0.0
                row["reason"] = "Literal count is zero."
            elif specs and resource_type in specs:
                if usage_catalog is None:
                    raise ValueError("Pricing specs require a regional or distributed catalog.")
                try:
                    rspec = resource_specs.get(resource_type) if resource_specs else None
                    if rspec is not None:
                        validate_resource_configuration(rspec, attributes)
                    amount, quote, notes = estimate_components(
                        usage_catalog, resource_region, attributes, count, specs[resource_type]
                    )
                except (ValueError, OfferCatalogError) as exc:
                    row["reason"] = f"Declarative component scenario unavailable: {exc}"
                else:
                    row["status"] = "manual-scenario"
                    row["monthly_usd"] = amount
                    if rspec is not None:
                        row["category"] = rspec.category
                    row["reason"] = (
                        "User-defined catalog component scenario; applicability, shared tiers, "
                        "component overlap, and other charges are not verified."
                    )
                    row["catalog_pricing"] = quote
                    for note in notes:
                        if note not in warnings:
                            warnings.append(note)
                    if rspec is not None and rspec.optimizations:
                        recs = evaluate_optimizations(
                            usage_catalog, resource_region, attributes, count, amount, rspec, warnings
                        )
                        if recs:
                            row["recommendations"] = recs
            elif zero_cost_categories is not None and zero_cost_categories.matches(resource_type):
                row["status"] = "no-direct-charge"
                row["monthly_usd"] = 0.0
                row["category"] = "zero_cost"
                row["reason"] = (
                    "No direct metered charge for this resource. Related services and usage may incur charges."
                )
            elif is_iam_no_direct_charge(resource_type) or resource_type in TerraformPlanScanner.NO_DIRECT_CHARGE_RESOURCES:
                if is_iam_no_direct_charge(resource_type):
                    description = (
                        "AWS IAM identity resources have no direct metered price; "
                        "services using these identities are evaluated separately."
                    )
                    url = TerraformPlanScanner.IAM_DOCUMENTATION_URL
                else:
                    description, url = TerraformPlanScanner.NO_DIRECT_CHARGE_RESOURCES[resource_type]
                row["status"] = "no-direct-charge"
                row["monthly_usd"] = 0.0
                row["reason"] = description + " Related usage and service charges are separate."
                row["documentation_url"] = url
            elif resource_type in _USAGE_FIELDS:
                row["reason"] = (
                    "Usage quantities are unknown; provide supported fields in --usage-file: "
                    + ", ".join(sorted(_USAGE_FIELDS[resource_type])) + "."
                )
            elif resource_type == "aws_instance":
                instance_type = _scalar(attributes.get("instance_type"))
                tenancy = _scalar(attributes.get("tenancy", "default"))
                if tenancy not in ("default",):
                    row["reason"] = "Instance tenancy is not known to be shared."
                elif "instance_market_options" in attributes:
                    row["reason"] = "Instance market options are not supported."
                elif isinstance(instance_type, str) and _INSTANCE_TYPE.fullmatch(instance_type):
                    price, quote, quantity = _monthly_plan_price(
                        pricing, resource_type, {"instance_type": instance_type}, resource_region
                    )
                    if price is not None and quote is not None and quote.unit == "Hrs" and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "Linux shared-tenancy On-Demand compute only; storage, "
                            "networking and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = "No matching instance price is available."
                else:
                    row["reason"] = "Instance type cannot be resolved to a literal."
            elif resource_type == "aws_nat_gateway":
                price, quote, quantity = _monthly_plan_price(
                    pricing, resource_type, {
                        "connectivity_type": _scalar(attributes.get("connectivity_type", "public")),
                        "availability_mode": _scalar(attributes.get("availability_mode", "zonal")),
                    }, resource_region
                )
                if price is not None and quote is not None and quantity is not None:
                    row["status"] = "partial"
                    row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                    row["reason"] = "Fixed hourly charge only; data processing is excluded."
                    row["catalog_pricing"] = {
                        "sku": quote.sku,
                        "unit": quote.unit,
                        "unit_price": quote.amount,
                        "effective_date": quote.effective_date,
                        "catalog_publication_date": quote.catalog_publication_date,
                        "quantity": quantity * count,
                    }
                else:
                    row["reason"] = "Public zonal NAT configuration and a matching price are required; regional and unknown modes are not modeled."
            elif resource_type == "aws_db_instance":
                instance_class = _scalar(attributes.get("instance_class"))
                engine = _scalar(attributes.get("engine"))
                multi_az = _scalar(attributes.get("multi_az"))
                if (
                    not isinstance(instance_class, str)
                    or not re.fullmatch(r"db\.[a-z0-9]+\.[a-z0-9]+", instance_class)
                    or engine not in ("mysql", "postgres", "mariadb")
                    or not isinstance(multi_az, bool)
                ):
                    row["reason"] = (
                        "A literal supported engine, instance class, and multi_az are required."
                    )
                else:
                    price, quote, quantity = _monthly_plan_price(
                        pricing, resource_type,
                        {"instance_class": instance_class, "engine": engine, "multi_az": multi_az},
                        resource_region,
                    )
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "On-Demand instance charge only; storage, backups, "
                            "extended support, and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = "No matching RDS instance price is available."
            elif resource_type == "aws_redshift_cluster":
                node_type = _scalar(attributes.get("node_type"))
                values = {
                    "node_type": node_type,
                    "cluster_type": _scalar(attributes.get("cluster_type")),
                    "number_of_nodes": _scalar(attributes.get("number_of_nodes")),
                    "multi_az": _scalar(attributes.get("multi_az")),
                }
                if (
                    not isinstance(node_type, str)
                    or not _INSTANCE_TYPE.fullmatch(node_type)
                    or "snapshot_identifier" in attributes
                    or "snapshot_arn" in attributes
                ):
                    row["reason"] = "Node type must be literal; snapshot restore is not supported."
                else:
                    price, quote, quantity = _monthly_plan_price(
                        pricing, resource_type, values, resource_region
                    )
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "Running single-AZ provisioned compute nodes only; managed storage, "
                            "snapshots, concurrency scaling and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = (
                            "A known single-AZ cluster type, node count and matching price are required."
                        )
            elif resource_type == "aws_opensearch_domain":
                if "dynamic" in attributes:
                    row["reason"] = "Dynamic blocks are not supported."
                else:
                    price, quote, quantity = _monthly_plan_price(pricing, resource_type, attributes, resource_region)
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "On-Demand data-node hours only; dedicated main, warm and coordinator nodes, "
                            "storage, extended support and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = "Literal data-node type and count and a matching price are required."
            elif resource_type == "aws_ebs_volume":
                # The provider default type is gp2; an omitted gp3 performance setting is the included baseline.
                volume_type = _scalar(attributes.get("type", "gp2"))
                size = _scalar(attributes.get("size"))
                iops = _scalar(attributes.get("iops", 3000))
                throughput = _scalar(attributes.get("throughput", 125))
                unmodeled = [
                    name for name in ("outpost_arn", "volume_initialization_rate") if name in attributes
                ]
                if unmodeled:
                    row["reason"] = (
                        "Price-affecting argument(s) are not modeled, so no price is derived: "
                        + ", ".join(unmodeled) + "."
                    )
                elif (
                    volume_type not in ("gp2", "gp3")
                    or type(size) is not int
                    or size <= 0
                    or (volume_type == "gp3" and (
                        type(iops) is not int or type(throughput) is not int
                        or iops != 3000 or throughput != 125
                    ))
                ):
                    row["reason"] = (
                        "A literal gp2/gp3 size and known gp3 baseline IOPS and throughput are required."
                    )
                else:
                    zone = _scalar(attributes.get("availability_zone"))
                    price, quote, quantity = _monthly_plan_price(
                        pricing, resource_type,
                        {
                            "type": volume_type, "size": size, "iops": iops, "throughput": throughput,
                            "availability_zone": zone if isinstance(zone, str) else None,
                        },
                        resource_region,
                    )
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "Storage charge only; snapshots, additional performance, "
                            "and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = "No matching EBS storage price is available."
            elif resource_type == "aws_eip":
                unmodeled = [
                    name for name in ("address", "ipam_pool_id", "network_border_group") if name in attributes
                ]
                values = {
                    "public_ipv4_pool": (
                        _scalar(attributes["public_ipv4_pool"]) if "public_ipv4_pool" in attributes else "amazon"
                    ),
                    "customer_owned_ipv4_pool": _scalar(attributes.get("customer_owned_ipv4_pool")),
                    "domain": _scalar(attributes.get("domain")),
                    **{name: "__unknown__" for name in unmodeled},
                }
                price, quote, quantity = (
                    _monthly_plan_price(pricing, resource_type, values, resource_region)
                    if not unmodeled else (None, None, None)
                )
                if price is not None and quote is not None and quantity is not None:
                    row["status"] = "partial"
                    row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                    row["reason"] = (
                        "Amazon-provided public IPv4 hourly charge only; in-use and idle addresses use the "
                        "same rate. Free-tier eligibility is not applied."
                    )
                    row["catalog_pricing"] = {
                        "sku": quote.sku,
                        "unit": quote.unit,
                        "unit_price": quote.amount,
                        "effective_date": quote.effective_date,
                        "catalog_publication_date": quote.catalog_publication_date,
                        "quantity": quantity * count,
                    }
                elif price == 0.0 and quote is None and values["customer_owned_ipv4_pool"]:
                    row["status"] = "no-direct-charge"
                    row["monthly_usd"] = 0.0
                    row["reason"] = (
                        "Customer-owned IPv4 addresses are not charged for public IPv4 usage. "
                        "Related services and usage are separate."
                    )
                    row["documentation_url"] = "https://aws.amazon.com/vpc/pricing/"
                else:
                    row["reason"] = (
                        "Only Amazon-provided addresses are priced; BYOIP, IPAM, border-group and "
                        "unresolved pool settings are unknown."
                    )
            elif resource_type == "aws_eks_cluster":
                if "outpost_config" in attributes:
                    row["reason"] = "Outposts cluster pricing is not supported."
                else:
                    quote = pricing.eks_standard_cluster_hourly_quote(resource_region)
                    if quote is not None:
                        row["status"] = "scenario"
                        row["monthly_usd"] = round(quote.amount * 730 * count, 2)
                        row["reason"] = (
                            "Standard-support scenario only; Kubernetes version support status "
                            "is not determined. Extended support, nodes, and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": 730 * count,
                        }
                    else:
                        row["reason"] = "No matching EKS standard-support price is available."
            elif resource_type == "aws_lb":
                # The provider default type is application.
                lb_type = _scalar(attributes.get("load_balancer_type", "application"))
                unmodeled = [
                    name for name in ("customer_owned_ipv4_pool", "minimum_load_balancer_capacity", "ipam_pools")
                    if name in attributes
                ]
                if lb_type not in ("application", "network"):
                    row["reason"] = "Load balancer type must be a literal application or network."
                elif unmodeled:
                    row["reason"] = (
                        "Price-affecting argument(s) are not modeled, so no price is derived: "
                        + ", ".join(unmodeled) + "."
                    )
                else:
                    price, quote, quantity = _monthly_plan_price(
                        pricing, resource_type, {"load_balancer_type": lb_type}, resource_region
                    )
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "Regional fixed hourly charge only; capacity units, public IPv4 "
                            "addresses, traffic, and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = "No matching load balancer price is available."
            if resource_type == "aws_instance" and row["status"] == "partial" and resource_region is not None:
                findings = TerraformScanner(region=resource_region)._scan_resource(
                    resource_type, address, attributes, path.name
                )
                enrich_findings(findings, pricing)
                recommendations = []
                for finding in findings:
                    alternative = finding.meta.get("alternative")
                    comparison = finding.meta.get("catalog_pricing", {}).get("alternative")
                    if (
                        not alternative or not isinstance(comparison, dict)
                        or comparison.get("currency") != "USD" or comparison.get("unit") != "Hrs"
                        or finding.optimized_monthly_cost is None
                        or comparison["unit_price"] >= row["catalog_pricing"]["unit_price"]
                    ):
                        continue
                    alternative_monthly = round(comparison["unit_price"] * 730 * count, 2)
                    recommendations.append({
                        "message": finding.recommendation,
                        "alternative": alternative,
                        "alternative_monthly_usd": alternative_monthly,
                        "catalog_pricing": {
                            **comparison, "quantity": 730 * count, "estimated_monthly_usd": alternative_monthly,
                        },
                        "limitations": "On-Demand Linux compute comparison only; verify workload and architecture compatibility.",
                    })
                if recommendations:
                    row["recommendations"] = recommendations
            if (
                resource_type == "aws_ebs_volume"
                and row["status"] == "partial"
                and _scalar(attributes.get("type")) == "gp2"
                and resource_region is not None
            ):
                size = _scalar(attributes.get("size"))
                alternative_price, alternative_quote, quantity = _monthly_plan_price(
                    pricing, resource_type,
                    {"type": "gp3", "size": size, "iops": 3000, "throughput": 125},
                    resource_region,
                )
                if (
                    alternative_price is not None and alternative_quote is not None
                    and alternative_quote.currency == "USD"
                    and alternative_quote.unit == "GB-Mo"
                    and quantity is not None
                    and alternative_quote.amount < row["catalog_pricing"]["unit_price"]
                ):
                    alternative_monthly = round(alternative_quote.amount * quantity * count, 2)
                    row["recommendations"] = [{
                        "message": "Consider gp3 instead of gp2.",
                        "alternative": "gp3",
                        "alternative_monthly_usd": alternative_monthly,
                        "catalog_pricing": {
                            "sku": alternative_quote.sku,
                            "unit": alternative_quote.unit,
                            "unit_price": alternative_quote.amount,
                            "effective_date": alternative_quote.effective_date,
                            "catalog_publication_date": alternative_quote.catalog_publication_date,
                            "quantity": quantity * count,
                            "estimated_monthly_usd": alternative_monthly,
                        },
                        "limitations": (
                            "Storage-only comparison with gp3 baseline performance; verify IOPS, "
                            "throughput, volume compatibility and additional performance charges."
                        ),
                    }]
            if row["status"] == "partial" and resource_type in EXCLUDED_COMPONENTS:
                row["excluded_components"] = EXCLUDED_COMPONENTS[resource_type]
            if compare_regions and row["monthly_usd"] is not None and row["status"] in {"partial", "scenario", "manual-scenario"}:
                row["region_comparisons"] = _region_comparisons(
                    row, resource_type, attributes, count, compare_regions, pricing, specs, usage_catalog
                )
            resources.append(row)

    unmatched = set(usage or {}) - used_usage
    if unmatched:
        raise ValueError(f"Usage addresses not found in the resolved configuration: {', '.join(sorted(unmatched))}.")

    publication_dates = {
        row["catalog_pricing"]["catalog_publication_date"]
        for row in resources
        if row["catalog_pricing"] and row["catalog_pricing"]["catalog_publication_date"]
    }
    if len(publication_dates) > 1:
        warnings.append("Prices use different catalog publication dates; see each resource.")
    return {
        "region_assumption": pricing.region,
        "catalog_publication_date": (
            next(iter(publication_dates)) if len(publication_dates) == 1
            else pricing.catalog_published_at if not publication_dates else None
        ),
        "pricing_source": pricing.source_name,
        "assumptions": [
            "The selected region is assumed when no resource or provider region is specified.",
            "Only supported static expressions, local Terraform modules and local Terragrunt inputs are resolved.",
            "Environment variables, explicit variable files, Terraform state and workspaces are not read; defaults may be overridden at runtime.",
            "Hourly charges assume 730 hours per month. Estimates are not actual spend.",
        ],
        "warnings": warnings,
        "cost_completeness": static_completeness(resources),
        "resources": resources,
    }

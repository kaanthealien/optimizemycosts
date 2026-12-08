"""Conservative estimates from local Terraform and Terragrunt configuration."""

from __future__ import annotations

import re
from pathlib import Path

from optimizemycosts.enrich import _fargate_service_plan_price, _monthly_plan_price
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
from optimizemycosts.pricing.model_validation import EXCLUDED_COMPONENTS, MODELS
from optimizemycosts.pricing.aurora import CLUSTER_REFERENCE, cluster_storage_tier
from optimizemycosts.pricing.price_guards import guard_attributes, guard_violation
from optimizemycosts.pricing.provider_defaults import apply_defaults
from optimizemycosts.pricing.usage_based import usage_reason
from optimizemycosts.recommendations import Context, recommend, recommend_project, summarize_recommendations
from optimizemycosts.pricing.no_direct_charge import CONDITIONAL_NO_DIRECT_CHARGE, is_iam_no_direct_charge
from optimizemycosts.report.completeness import OPERATING_SYSTEM_EFFECT, static_completeness
from optimizemycosts.pricing.offer_catalog import OfferCatalogError
from optimizemycosts.pricing.usage import (
    CatalogProductAmbiguous, CatalogProductNotFound,
    ManualCatalogScenario, ManualCatalogScenarios, ManualCatalogSelector, ManualCatalogSelectors,
    PriceCatalog, UsageSpec, _USAGE_FIELDS, estimate_catalog_scenario, estimate_catalog_scenarios,
    estimate_catalog_selector, estimate_usage,
)
from optimizemycosts.pricing.usage_profiles import UsageProfile, profile_usage
from optimizemycosts.scanner.static_modules import _instances, _resolve, _resource_region, resolve_static_project
from optimizemycosts.scanner.terraform import (
    TerraformPlanScanner, _ecs_architecture, _ecs_cpu_units, _ecs_memory_mib,
    _elasticache_node_count, _iter_resources, _scalar, _unquote,
)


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


def _static_resources(document: dict, variables: dict | None = None, locals_: dict | None = None):
    for resource_type, name, attributes in _iter_resources(document):
        if "for_each" not in attributes:
            yield resource_type, name, attributes
            continue
        instances = _instances(attributes)
        if instances is None:
            yield resource_type, name, attributes
            continue
        for suffix, context in instances:
            resolved = _resolve(attributes, variables or {}, locals_ or {}, context)
            resolved.pop("for_each")
            yield resource_type, name + suffix, resolved


# Resource types whose static estimate follows the shared model: guard table, documented provider
# defaults and the same price function the plan path uses.
STATIC_MODELS = frozenset({
    "aws_instance", "aws_nat_gateway", "aws_db_instance", "aws_redshift_cluster", "aws_opensearch_domain",
    "aws_ebs_volume", "aws_eip", "aws_lb", "aws_elasticache_replication_group",
    "aws_kms_key", "aws_secretsmanager_secret", "aws_cloudwatch_metric_alarm",
    "aws_cloudwatch_composite_alarm", "aws_cloudwatch_dashboard",
    "aws_route53_zone", "aws_route53_health_check", "aws_route53profiles_profile", "aws_wafv2_web_acl",
    "aws_dynamodb_table", "aws_elasticache_cluster", "aws_mq_broker", "aws_autoscaling_group", "aws_vpc_endpoint",
    "aws_rds_cluster_instance", "aws_vpn_connection", "aws_ec2_transit_gateway_vpc_attachment",
})


# Types the static path can price; an unknown row of these types outside the bundled regions is
# explained instead of reported with the generic catalog reason.
_PRICED_TYPES = STATIC_MODELS | {"aws_ecs_service", "aws_eks_cluster"}


def operating_system_assumption(pricing: object) -> dict | None:
    value = getattr(pricing, "assumed_operating_system", "linux")
    if value is None:
        return None
    return {
        "id": "operating_system", "value": value,
        "source": getattr(pricing, "assumed_operating_system_source", "default"),
        "effect": OPERATING_SYSTEM_EFFECT,
    }


def _configured_arguments(attributes: dict) -> frozenset[str]:
    # In Terraform HCL, an argument set to null is equivalent to omitting it.
    return frozenset(name for name, value in attributes.items() if _scalar(value) is not None)


def _static_values(resource_type: str, attributes: dict) -> dict:
    """The argument values the plan path would see, from static configuration.

    Only reviewed arguments (priced and guarded) are read. An unresolved expression stays a string
    and is rejected by the guard table or the price function; documented defaults apply only to
    arguments the configuration omits.
    """
    spec = MODELS[resource_type]
    names = spec.priced_attributes | spec.guard_attributes
    values = {name: _scalar(attributes[name]) for name in names if name in attributes}
    return apply_defaults(resource_type, values, _configured_arguments(attributes))


def _fill_priced_row(row: dict, quote, quantity: int, count: int, reason: str, monthly_usd: float | None = None) -> None:
    row["status"] = "partial"
    row["monthly_usd"] = round(monthly_usd * count, 2) if monthly_usd is not None else round(quote.amount * quantity * count, 2)
    row["reason"] = reason
    row["catalog_pricing"] = {
        "sku": quote.sku,
        "unit": quote.unit,
        "unit_price": quote.amount,
        "effective_date": quote.effective_date,
        "catalog_publication_date": quote.catalog_publication_date,
        "quantity": quantity * count,
    }


_STATIC_SCOPE = {
    "aws_instance": "Linux shared-tenancy On-Demand compute only; storage, networking and other charges are excluded.",
    "aws_nat_gateway": "Fixed hourly charge only; data processing is excluded.",
    "aws_db_instance": "On-Demand instance charge only; storage, backups, extended support and other charges are excluded.",
    "aws_redshift_cluster": (
        "Running single-AZ provisioned compute nodes only; managed storage, snapshots, concurrency scaling "
        "and other charges are excluded."
    ),
    "aws_opensearch_domain": (
        "On-Demand data and dedicated main node hours only; storage, extended support and other charges are excluded."
    ),
    "aws_ebs_volume": "Storage charge only; snapshots, additional performance, and other charges are excluded.",
    "aws_eip": (
        "Amazon-provided public IPv4 hourly charge only; in-use and idle addresses use the same rate. "
        "Free-tier eligibility is not applied."
    ),
    "aws_lb": (
        "Regional fixed hourly charge only; capacity units, public IPv4 addresses, traffic, and other "
        "charges are excluded."
    ),
    "aws_elasticache_replication_group": (
        "Provisioned node-hours only; backups, data transfer and other charges are excluded."
    ),
    "aws_kms_key": (
        "Key storage for one key version only; rotation adds up to two key-months later, and requests are excluded."
    ),
    "aws_secretsmanager_secret": "Secret storage only; API calls are excluded and the free trial is not applied.",
    "aws_cloudwatch_metric_alarm": "Single-metric alarm charge only; the account-wide free tier is not applied.",
    "aws_cloudwatch_composite_alarm": "Composite alarm monthly charge only; referenced child alarms and notifications are billed separately.",
    "aws_cloudwatch_dashboard": "Dashboard monthly charge only; the account-wide 3-dashboard free tier and API requests are excluded.",
    "aws_route53_zone": "Hosted zone base monthly charge (first 25 hosted zones rate); volume discounts above 25 zones and DNS queries are excluded.",
    "aws_route53_health_check": "Calculated/CloudWatch health check monthly charge only (AWS endpoint rate); the first-50 free tier is not applied.",
    "aws_route53profiles_profile": "Route 53 Profile base package hours only (includes up to 100 VPC associations); extra VPC associations are billed separately.",
    "aws_wafv2_web_acl": "Base WAFv2 Web ACL monthly charge only; rules, managed rule groups, requests and Shield Advanced waivers are excluded.",
    "aws_dynamodb_table": "Provisioned STANDARD RCU/WCU hours only (730h/month); storage, backups, streams, GSIs, replicas and the 25 RCU/WCU free tier are excluded.",
    "aws_elasticache_cluster": "Standalone ElastiCache On-Demand node-hours only; backups and data transfer are excluded.",
    "aws_mq_broker": "Amazon MQ broker instance hours only; EFS/EBS storage, data transfer and CRDR replication are excluded.",
    "aws_autoscaling_group": "Linux shared-tenancy On-Demand compute for fixed desired_capacity/min_size from a same-module launch_template; dynamic scaling, storage and transfer are excluded.",
    "aws_vpc_endpoint": (
        "Interface endpoint hours per Availability Zone only; data processing and cross-Region transfer are excluded."
    ),
    "aws_vpn_connection": (
        "Standard ipsec.1 connection hours only; Transit Gateway attachment, data transfer, acceleration, "
        "tunnel IPv4, logging, and Secrets Manager charges are excluded."
    ),
    "aws_ec2_transit_gateway_vpc_attachment": (
        "Transit Gateway VPC attachment hours only; data processing and transfer are excluded."
    ),
    "aws_rds_cluster_instance": (
        "Aurora provisioned instance hours only, at the rate of the cluster's storage type; storage, I/O, backups "
        "and other charges are excluded."
    ),
}


def _dynamic_labels(blocks: object) -> set[str] | None:
    """Labels of ``dynamic "<label>"`` blocks, or None if the structure is not recognised."""
    if isinstance(blocks, dict):
        blocks = [blocks]
    if not isinstance(blocks, list):
        return None
    labels = set()
    for block in blocks:
        if not isinstance(block, dict):
            return None
        for key, body in block.items():
            if key == "__is_block__":
                continue
            # A dynamic block whose for_each resolved to an empty collection generates nothing.
            if isinstance(body, dict) and body.get("for_each") in ([], {}):
                continue
            labels.add(str(_unquote(key)))
    return labels


_AURORA_CLUSTER_ARGUMENTS = ("engine", "storage_type", *guard_attributes("aws_rds_cluster"))
_ENGINE_REFERENCE = re.compile(r"(?:\$\{)?aws_rds_cluster\.([A-Za-z0-9_-]+)(?:\[\d+\])?\.engine\}?")


def _static_aurora_tier(values: dict, siblings: dict, prefix: str) -> tuple[dict | None, str | None]:
    """The Aurora instance values with the storage tier of its cluster, or the reason there are none."""
    reference = values.get("cluster_identifier")
    match = CLUSTER_REFERENCE.fullmatch(reference) if isinstance(reference, str) else None
    cluster = siblings.get((prefix, "aws_rds_cluster", match.group("name"))) if match else None
    if cluster is None:
        return None, "The cluster must be an aws_rds_cluster of the same module so its storage type can be read."
    count = _scalar(cluster.get("count", 1))
    if type(count) is not int or count < 1:
        return None, "The cluster count cannot be resolved to at least one cluster."
    if "dynamic" in cluster:
        labels = _dynamic_labels(cluster["dynamic"])
        if labels is None or labels & set(_AURORA_CLUSTER_ARGUMENTS):
            return None, "Dynamic blocks on the cluster can change its storage type or mode."
    cluster_values = {name: _scalar(cluster[name]) for name in _AURORA_CLUSTER_ARGUMENTS if name in cluster}
    cluster_values = apply_defaults("aws_rds_cluster", cluster_values, _configured_arguments(cluster))
    tier, reason = cluster_storage_tier(cluster_values)
    if tier is None:
        return None, reason
    engine = values.get("engine")
    reference_engine = _ENGINE_REFERENCE.fullmatch(engine) if isinstance(engine, str) else None
    if reference_engine is not None:
        if reference_engine.group(1) != match.group("name"):
            return None, "The instance engine must come from its own cluster."
        engine = cluster_values["engine"]
    if engine != cluster_values["engine"]:
        return None, "The instance engine differs from its cluster's engine."
    return {"instance_class": values.get("instance_class"), "engine": engine, "storage_tier": tier}, None


_LAUNCH_TEMPLATE_REF = re.compile(r"^\$\{aws_launch_template\.([A-Za-z0-9_-]+)\.(?:id|name)\}$")


def _static_asg_values(values: dict, siblings: dict, prefix: str) -> tuple[dict | None, str]:
    capacity = values.get("desired_capacity")
    if capacity is None:
        capacity = values.get("min_size")
    if type(capacity) is not int or capacity < 1:
        return None, "A literal positive desired_capacity (or min_size when desired_capacity is omitted) is required."
    lt_block = _scalar(values.get("launch_template"))
    if not isinstance(lt_block, dict):
        return None, "A launch_template block referencing a same-module aws_launch_template is required."
    ref = _scalar(lt_block.get("id")) or _scalar(lt_block.get("name"))
    match = _LAUNCH_TEMPLATE_REF.fullmatch(ref) if isinstance(ref, str) else None
    template = siblings.get((prefix, "aws_launch_template", match.group(1))) if match else None
    if template is None:
        return None, "The launch_template must reference an aws_launch_template in the same module."
    if _scalar(template.get("instance_market_options")) not in (None, [], {}):
        return None, "Spot or custom instance_market_options on the launch template are not modeled."
    instance_type = _scalar(template.get("instance_type"))
    if not (isinstance(instance_type, str) and _INSTANCE_TYPE.fullmatch(instance_type)):
        return None, "Launch template instance_type cannot be resolved to a literal."
    return {"instance_type": instance_type, "desired_capacity": capacity}, ""


def _price_static_model(
    row: dict, resource_type: str, attributes: dict, pricing, region: str, count: int,
    siblings: dict | None = None, prefix: str = "",
) -> None:
    if "dynamic" in attributes:
        labels = _dynamic_labels(attributes["dynamic"])
        model = MODELS.get(resource_type)
        priced = sorted(labels - model.neutral_attributes) if model is not None and labels is not None else None
        if priced is None or priced:
            detail = f": {', '.join(priced)}" if priced else ""
            row["reason"] = f"Dynamic blocks that can change the price are not supported{detail}."
            return
        # Every dynamic block was reviewed as having no effect on this model's price.
        attributes = {key: value for key, value in attributes.items() if key != "dynamic"}
    values = _static_values(resource_type, attributes)
    violation = guard_violation(resource_type, values)
    if violation is not None:
        row["reason"] = f"Outside the reviewed model, so no price is derived: {violation}"
        return
    if resource_type == "aws_instance":
        instance_type = values.get("instance_type")
        if not (isinstance(instance_type, str) and _INSTANCE_TYPE.fullmatch(instance_type)):
            row["reason"] = "Instance type cannot be resolved to a literal."
            return
        if operating_system_assumption(pricing) is None:
            row["reason"] = "The operating system is not assumed (--assume-os none), so the EC2 price is unknown."
            return
    elif resource_type == "aws_rds_cluster_instance":
        instance_class = values.get("instance_class")
        if not isinstance(instance_class, str) or instance_class == "db.serverless":
            row["reason"] = "Serverless v2 capacity is billed per ACU-hour and a literal instance class is required."
            return
        values, reason = _static_aurora_tier(values, siblings or {}, prefix)
        if values is None:
            row["reason"] = reason
            return
    elif resource_type == "aws_elasticache_replication_group":
        nodes, _ = _elasticache_node_count(values)
        values = {"node_type": values.get("node_type"), "engine": values.get("engine"), "num_cache_clusters": nodes}
        if nodes is None:
            row["reason"] = "A literal node count (or shard and replica counts) is required."
            return
    elif resource_type == "aws_autoscaling_group":
        if operating_system_assumption(pricing) is None:
            row["reason"] = "The operating system is not assumed (--assume-os none), so the EC2 price is unknown."
            return
        values, reason = _static_asg_values(values, siblings or {}, prefix)
        if values is None:
            row["reason"] = reason
            return
    price, quote, quantity = _monthly_plan_price(pricing, resource_type, values, region)
    if resource_type == "aws_eip" and price == 0.0 and quote is None and values.get("customer_owned_ipv4_pool"):
        row["status"] = "no-direct-charge"
        row["monthly_usd"] = 0.0
        row["reason"] = (
            "Customer-owned IPv4 addresses are not charged for public IPv4 usage. "
            "Related services and usage are separate."
        )
        row["documentation_url"] = "https://aws.amazon.com/vpc/pricing/"
        return
    expected_unit = {
        "aws_ebs_volume": "GB-Mo",
        "aws_kms_key": "Keys",
        "aws_secretsmanager_secret": "Secrets",
        "aws_cloudwatch_metric_alarm": "Alarms",
        "aws_cloudwatch_composite_alarm": "Alarms",
        "aws_cloudwatch_dashboard": "Dashboards",
        "aws_route53_zone": "HostedZone",
        "aws_route53_health_check": "Mo",
        "aws_wafv2_web_acl": "Month",
        "aws_dynamodb_table": "WriteCapacityUnit-Hrs",
        "aws_ec2_transit_gateway_vpc_attachment": "hour",
    }.get(resource_type, "Hrs")
    if price is None or quote is None or quantity is None or quote.unit != expected_unit:
        row["reason"] = "A literal supported configuration and a matching catalog price are required."
        return
    override_monthly = price if (
        (resource_type == "aws_ebs_volume" and values.get("type") == "gp3" and (
            values.get("iops", 3000) != 3000 or values.get("throughput", 125) != 125
        ))
        or resource_type == "aws_dynamodb_table"
    ) else None
    _fill_priced_row(row, quote, quantity, count, _STATIC_SCOPE[resource_type], monthly_usd=override_monthly)
    # The recommendation rules re-price alternatives from exactly these values.
    row["_values"] = values
    if resource_type in ("aws_instance", "aws_autoscaling_group"):
        assumption = operating_system_assumption(pricing)
        row["applied_assumptions"] = [assumption] if assumption else []


def _free_reason(
    resource_type: str, categories: ZeroCostCategories | None, attributes: dict | None = None,
) -> tuple[str, str | None, bool] | None:
    """(description, documentation url, from the categories file) for a no-direct-charge type, else None."""
    if categories is not None and categories.matches(resource_type):
        return (
            "No direct metered charge for this resource. Related services and usage may incur charges.", None, True,
        )
    if is_iam_no_direct_charge(resource_type):
        return (
            "AWS IAM identity resources have no direct metered price; services using these identities are "
            "evaluated separately.",
            TerraformPlanScanner.IAM_DOCUMENTATION_URL, False,
        )
    if resource_type in TerraformPlanScanner.NO_DIRECT_CHARGE_RESOURCES:
        description, url = TerraformPlanScanner.NO_DIRECT_CHARGE_RESOURCES[resource_type]
        return description, url, False
    if resource_type in CONDITIONAL_NO_DIRECT_CHARGE and attributes is not None:
        description, url, is_free = CONDITIONAL_NO_DIRECT_CHARGE[resource_type]
        values = {key: _scalar(value) for key, value in attributes.items() if key != "dynamic"}
        if "dynamic" in attributes:
            labels = _dynamic_labels(attributes["dynamic"])
            if labels is None:
                return None
            # A dynamic block may generate its block, so the predicate sees it as configured.
            values.update({label: [{}] for label in labels if label not in values})
        if is_free(values):
            return description, url, False
    return None


def _apply_free(
    row: dict, resource_type: str, categories: ZeroCostCategories | None, attributes: dict | None = None,
) -> None:
    description, url, from_categories = _free_reason(resource_type, categories, attributes)  # type: ignore[misc]
    row["status"] = "no-direct-charge"
    row["monthly_usd"] = 0.0
    if from_categories:
        row["category"] = "zero_cost"
        row["reason"] = description
    else:
        row["reason"] = description + " Related usage and service charges are separate."
    if url is not None:
        row["documentation_url"] = url


_TASK_REFERENCE = re.compile(r"(?:\$\{)?aws_ecs_task_definition\.([A-Za-z0-9_-]+)\.(?:arn|id|family|revision)\}?")


def _price_ecs_service(
    row: dict, attributes: dict, siblings: dict, prefix: str, pricing, region: str, count: int,
) -> None:
    """Fargate vCPU and memory for the desired tasks of a service, from its task definition."""
    launch_type = _scalar(attributes.get("launch_type"))
    if launch_type != "FARGATE" or "capacity_provider_strategy" in attributes or "dynamic" in attributes:
        row["reason"] = "Only a literal FARGATE launch type without a capacity provider strategy is priced."
        return
    desired = _scalar(attributes.get("desired_count"))
    if isinstance(desired, bool) or not isinstance(desired, int) or desired < 0:
        row["reason"] = "A literal desired_count is required; autoscaling and unresolved counts are unknown."
        return
    reference = _scalar(attributes.get("task_definition"))
    match = _TASK_REFERENCE.fullmatch(reference) if isinstance(reference, str) else None
    task_attrs = siblings.get((prefix, "aws_ecs_task_definition", match.group(1))) if match else None
    if task_attrs is None:
        row["reason"] = "The task definition must be a resource of the same module so its size can be read."
        return
    if "ephemeral_storage" in task_attrs or "dynamic" in task_attrs:
        row["reason"] = "Task definitions with extra ephemeral storage are not priced."
        return
    task = {
        "cpu_units": _ecs_cpu_units(_scalar(task_attrs.get("cpu"))),
        "memory_mib": _ecs_memory_mib(_scalar(task_attrs.get("memory"))),
        "architecture": _ecs_architecture(_scalar(task_attrs.get("runtime_platform"))),
    }
    price, quote, quantity = _fargate_service_plan_price(pricing, task, desired * count, "FARGATE", region)
    if price is None or quote is None or quantity is None:
        row["reason"] = "A literal task CPU and memory, a Linux platform and a matching Fargate price are required."
        return
    row["status"] = "partial"
    row["monthly_usd"] = price
    row["_ecs"] = (task, desired * count)
    row["reason"] = (
        "Linux Fargate vCPU and memory for the desired tasks only; autoscaling, ephemeral storage, load "
        "balancers, data transfer and other charges are excluded."
    )
    row["catalog_pricing"] = {
        "sku": quote.sku, "unit": quote.unit, "unit_price": quote.amount,
        "effective_date": quote.effective_date, "catalog_publication_date": quote.catalog_publication_date,
        "quantity": quantity,
    }


def _validate_usage_configuration(
    address: str, resource_type: str, attributes: dict, selected_usage: dict,
) -> str | None:
    values = apply_defaults(
        resource_type,
        {key: _scalar(value) for key, value in attributes.items()},
        _configured_arguments(attributes),
    )
    if resource_type == "aws_lambda_function":
        architecture = _scalar(values.get("architectures"))
        if architecture not in ("x86_64", "arm64"):
            raise ValueError(f"{address}: a literal x86_64 or arm64 architecture is required.")
        return architecture
    if resource_type == "aws_cloudwatch_log_group":
        if values.get("log_group_class") != "STANDARD":
            raise ValueError(f"{address}: explicit STANDARD log_group_class is required.")
    elif resource_type == "aws_apigatewayv2_api":
        if values.get("protocol_type") != "HTTP":
            raise ValueError(f"{address}: explicit HTTP protocol_type is required.")
    elif resource_type == "aws_sqs_queue":
        fifo = values.get("fifo_queue")
        if type(fifo) is not bool:
            raise ValueError(f"{address}: explicit boolean fifo_queue is required.")
        if not fifo and "monthly_fifo_request_units" in selected_usage:
            raise ValueError(f"{address}: FIFO request units require a FIFO queue.")
    elif resource_type == "aws_dynamodb_table":
        if values.get("billing_mode") != "PAY_PER_REQUEST" or values.get("table_class") != "STANDARD":
            raise ValueError(f"{address}: explicit PAY_PER_REQUEST billing and STANDARD table class are required.")
    elif resource_type == "aws_sns_topic":
        fifo = values.get("fifo_topic")
        if type(fifo) is not bool:
            raise ValueError(f"{address}: explicit boolean fifo_topic is required.")
        if fifo and "monthly_standard_request_units" in selected_usage:
            raise ValueError(f"{address}: Standard request units require a Standard topic.")
        if not fifo and "monthly_fifo_publish_requests" in selected_usage:
            raise ValueError(f"{address}: FIFO publish requests require a FIFO topic.")
    elif resource_type == "aws_athena_workgroup":
        configuration = values.get("configuration")
        engine = _scalar(configuration.get("engine_version")) if isinstance(configuration, dict) else None
        version = _scalar(engine.get("selected_engine_version")) if isinstance(engine, dict) else None
        expected = (
            "PySpark engine version 3" if "monthly_spark_billable_dpu_hours" in selected_usage
            else "Athena engine version 3"
        )
        if (
            "dynamic" in attributes or not isinstance(configuration, dict)
            or "dynamic" in configuration or not isinstance(engine, dict)
            or version != expected or len(selected_usage) != 1
        ):
            raise ValueError(f"{address}: one usage field matching explicit {expected} configuration is required.")
    elif resource_type == "aws_kinesis_stream":
        mode = values.get("stream_mode_details")
        shard_count = values.get("shard_count")
        if (
            "dynamic" in attributes or not isinstance(mode, dict)
            or _scalar(mode.get("stream_mode")) != "PROVISIONED"
            or type(shard_count) is not int or shard_count < 1
        ):
            raise ValueError(f"{address}: explicit PROVISIONED stream mode and positive shard_count are required.")
    elif resource_type == "aws_nat_gateway":
        if values.get("connectivity_type") != "public" or values.get("availability_mode") != "zonal":
            raise ValueError(f"{address}: NAT Gateway usage scenarios require public zonal connectivity.")
    elif resource_type == "aws_lb":
        lb_type = values.get("load_balancer_type")
        if lb_type not in ("application", "network"):
            raise ValueError(f"{address}: explicit application or network load_balancer_type is required.")
        if lb_type == "application" and set(selected_usage) & {"monthly_nlb_hours", "monthly_nlb_lcu_hours"}:
            raise ValueError(f'{address}: NLB usage fields require load_balancer_type = "network".')
        if lb_type == "network" and set(selected_usage) & {"monthly_alb_hours", "monthly_alb_lcu_hours"}:
            raise ValueError(f'{address}: ALB usage fields require load_balancer_type = "application".')
    elif resource_type == "aws_flow_log":
        dest = values.get("log_destination_type")
        if dest not in ("cloud-watch-logs", "s3"):
            raise ValueError(f"{address}: explicit cloud-watch-logs or s3 log_destination_type is required.")
        if dest == "cloud-watch-logs" and "monthly_s3_delivered_gb" in selected_usage:
            raise ValueError(f'{address}: S3 delivery usage requires log_destination_type = "s3".')
        if dest == "s3" and "monthly_cloudwatch_ingested_gb" in selected_usage:
            raise ValueError(f'{address}: CloudWatch ingestion usage requires log_destination_type = "cloud-watch-logs".')
    return None


def estimate_root_module(
    root: Path, pricing: PublicCatalogPricing, *,
    usage: dict[str, UsageSpec] | None = None, usage_catalog: PriceCatalog | None = None,
    specs: dict[str, tuple[ComponentSpec, ...]] | None = None,
    resource_specs: dict[str, ResourceSpec] | None = None,
    zero_cost_categories: ZeroCostCategories | None = None,
    compare_regions: tuple[str, ...] = (),
    source_map: dict[str, Path] | None = None,
    assume_unresolved_region: bool = False,
    assumed_region_source: str = "default",
    usage_profile: UsageProfile | None = None,
) -> dict:
    """Estimate selected components from statically resolved local configuration.

    ``assumed_region_source`` says where the assumed region came from (cli, environment or default);
    ``assume_unresolved_region`` also applies it to provider regions that cannot be resolved.
    """
    if resource_specs is not None and specs is None:
        specs = {k: v.components for k, v in resource_specs.items()}
    if usage_profile not in (None, "small", "medium", "large"):
        raise ValueError(f"Unknown usage profile: {usage_profile}.")
    if usage_profile is not None and usage_catalog is None:
        raise ValueError("Usage profiles require a regional or distributed catalog.")
    if any(not isinstance(region, str) or not _REGION.fullmatch(region) for region in compare_regions):
        raise ValueError("Comparison regions must be valid AWS region codes.")
    if len(set(compare_regions)) != len(compare_regions):
        raise ValueError("Comparison regions must be unique.")
    modules, resources, warnings = resolve_static_project(root, pricing.region, source_map=source_map)
    used_usage: set[str] = set()
    seen_addresses: set[str] = set()
    documents = [
        (path, document, module.prefix, module.providers, module.variables, module.locals)
        for module in modules for path, document in module.documents
    ]
    # Resources of the same module by (module prefix, type, name), so a service can read its task definition.
    siblings: dict[tuple[str, str, str], dict] = {
        (prefix, rtype, rname): rattrs
        for _path, doc, prefix, _providers, _variables, _locals in documents
        for rtype, rname, rattrs in _static_resources(doc, _variables, _locals)
    }
    for path, document, prefix, providers, variables, locals_ in documents:
        for resource_type, name, attributes in _static_resources(document, variables, locals_):
            if not resource_type.startswith("aws_"):
                continue
            resource_region, region_source, region_error = _resource_region(
                attributes, providers, pricing.region, assume_unresolved=assume_unresolved_region,
            )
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
                "resource_type": resource_type,
                "file": path.name,
                "region": resource_region,
                "region_source": region_source,
                "status": "unknown",
                "monthly_usd": None,
                "reason": usage_reason(resource_type) or "Resource type is not supported by static estimation.",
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
                architecture = _validate_usage_configuration(
                    address, resource_type, attributes, selected_usage,
                )
                if (
                    resource_type == "aws_athena_workgroup"
                    and "monthly_spark_billable_dpu_hours" in selected_usage
                    and resource_region not in ATHENA_PYSPARK_V3_REGIONS
                ):
                    row["reason"] = (
                        f"PySpark engine version 3 is not documented as available in {resource_region}; "
                        f"no price is derived. Source: {ATHENA_SPARK_DOC}"
                    )
                    resources.append(row)
                    continue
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
            dynamic_count = "for_each" in attributes or type(count) is not int or count < 0
            if _free_reason(resource_type, zero_cost_categories, attributes) is not None and count != 0:
                # A free resource costs nothing for any count and in any region, so an unresolved
                # count, for_each or region does not make it unknown.
                _apply_free(row, resource_type, zero_cost_categories, attributes)
            elif count == 0:
                row["status"] = "not-created"
                row["monthly_usd"] = 0.0
                row["reason"] = "Literal count is zero."
            elif resource_type in _USAGE_FIELDS and resource_type not in STATIC_MODELS and not (specs and resource_type in specs):
                # A fixed-fee model (KMS keys, secrets) prices the configured part without usage;
                # an explicit --usage-file entry above still takes precedence. Purely usage-based
                # resources stay usage-based even when count/for_each or provider region is unresolved.
                row["reason"] = (
                    "Usage quantities are unknown; provide supported fields in --usage-file: "
                    + ", ".join(sorted(_USAGE_FIELDS[resource_type])) + "."
                )
                if dynamic_count:
                    row["reason"] += " Resource count or for_each cannot be resolved."
                row["unknown_category"] = "usage-based"
            elif usage_reason(resource_type) is not None and resource_type not in _PRICED_TYPES and not (specs and resource_type in specs):
                if dynamic_count:
                    row["reason"] += " Resource count or for_each cannot be resolved."
                row["unknown_category"] = "usage-based"
            elif dynamic_count:
                row["reason"] = "Resource count or for_each cannot be resolved."
                row["unknown_category"] = "unresolved"
            elif region_error or resource_region is None:
                row["reason"] = region_error or "Resource region cannot be resolved."
                row["unknown_category"] = "unresolved"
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
            elif resource_type == "aws_ecs_service":
                _price_ecs_service(row, attributes, siblings, prefix, pricing, resource_region, count)
            elif resource_type in STATIC_MODELS:
                _price_static_model(row, resource_type, attributes, pricing, resource_region, count, siblings, prefix)
                if row["monthly_usd"] is None and resource_type in _USAGE_FIELDS:
                    row["reason"] += (
                        " Usage quantities are unknown; provide supported fields in --usage-file: "
                        + ", ".join(sorted(_USAGE_FIELDS[resource_type])) + "."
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
            if row["status"] == "unknown" and "unknown_category" not in row:
                row["unknown_category"] = "unresolved" if resource_type in _PRICED_TYPES else "unsupported"
            # Resources that are not created (count = 0) or whose count is unresolved get no advice.
            if resource_region is not None and row["status"] != "not-created" and (
                row["monthly_usd"] is not None or (type(count) is int and count > 0 and "for_each" not in attributes)
            ):
                recommendations = recommend(Context(
                    address, resource_type, attributes, row, count if type(count) is int and count > 0 else 1,
                    resource_region, pricing, row.get("_values"),
                ))
                if recommendations:
                    row.setdefault("recommendations", []).extend(recommendations)
            row["_attributes"] = attributes
            if row["status"] == "partial" and resource_type in EXCLUDED_COMPONENTS:
                row["excluded_components"] = EXCLUDED_COMPONENTS[resource_type]
            if compare_regions and row["monthly_usd"] is not None and row["status"] in {"partial", "scenario", "manual-scenario"}:
                row["region_comparisons"] = _region_comparisons(
                    row, resource_type, attributes, count, compare_regions, pricing, specs, usage_catalog
                )
            if usage_profile is not None and resource_type in _USAGE_FIELDS and row["status"] != "not-created":
                profile_result = {"profile": usage_profile, "status": "unavailable"}
                row["usage_profile"] = profile_result
                try:
                    if type(count) is not int or count != 1 or "for_each" in attributes:
                        raise ValueError("A single resolved resource without for_each is required.")
                    if region_error or resource_region is None:
                        raise ValueError(region_error or "Resource region cannot be resolved.")
                    if (
                        resource_type in STATIC_MODELS
                        and row["monthly_usd"] is None
                        and not (
                            resource_type == "aws_dynamodb_table"
                            and _scalar(attributes.get("billing_mode")) == "PAY_PER_REQUEST"
                        )
                    ):
                        raise ValueError("The fixed-cost configuration could not be priced.")
                    normalized = apply_defaults(
                        resource_type,
                        {key: _scalar(value) for key, value in attributes.items()},
                        _configured_arguments(attributes),
                    )
                    configuration = normalized.get("configuration")
                    if isinstance(configuration, dict):
                        configuration = {key: _scalar(value) for key, value in configuration.items()}
                        engine = configuration.get("engine_version")
                        if isinstance(engine, dict):
                            configuration["engine_version"] = {key: _scalar(value) for key, value in engine.items()}
                        normalized["configuration"] = configuration
                    quantities = profile_usage(usage_profile, resource_type, normalized)
                    architecture = _validate_usage_configuration(address, resource_type, attributes, quantities)
                    if (
                        resource_type == "aws_athena_workgroup"
                        and "monthly_spark_billable_dpu_hours" in quantities
                        and resource_region not in ATHENA_PYSPARK_V3_REGIONS
                    ):
                        raise ValueError(
                            f"PySpark engine version 3 is not documented as available in {resource_region}. "
                            f"Source: {ATHENA_SPARK_DOC}"
                        )
                except ValueError as exc:
                    profile_result["reason"] = str(exc)
                else:
                    if usage_catalog is None:
                        raise ValueError("Usage profiles require a regional or distributed catalog.")
                    try:
                        amount, quote, notes = estimate_usage(
                            usage_catalog, resource_region, resource_type, quantities, architecture=architecture,
                        )
                    except (CatalogProductNotFound, CatalogProductAmbiguous, OfferCatalogError) as exc:
                        profile_result["reason"] = f"Profile catalog pricing unavailable: {exc}"
                    else:
                        profile_result.update({
                            "status": "scenario",
                            "monthly_usd": amount,
                            "quantities": {key: str(value) for key, value in quantities.items()},
                            "catalog_pricing": quote,
                            "warnings": notes,
                            "reason": (
                                "Illustrative usage profile, not measured usage. Only the listed components are "
                                "priced; catalog tiers can include free allowances, while account-wide usage, "
                                "discounts and other charges are excluded. Do not add this amount to the "
                                "resource's baseline because components can overlap."
                            ),
                        })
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
    recommend_project(resources)
    for row in resources:
        for private in ("_values", "_ecs", "_attributes"):
            row.pop(private, None)
    recommendation_summary = summarize_recommendations(resources)
    bundled = getattr(pricing, "catalog_regions", lambda: None)()
    if bundled:
        for row in resources:
            if (
                row["status"] == "unknown" and row.get("region") and row["region"] not in bundled
                and row.get("resource_type") in _PRICED_TYPES
            ):
                row["reason"] = (
                    f"{row['region']} is not in the bundled catalog ({', '.join(sorted(bundled))}); "
                    "re-run with --fetch to download public price shards from the OCI catalog, or use "
                    "--pricing-source distributed / aws-regional."
                    if getattr(pricing, "strict_offline", getattr(pricing, "offline", False))
                    or getattr(pricing, "fetch_required", None)
                    else f"{row['region']} is not in the bundled catalog ({', '.join(sorted(bundled))}) "
                    "and could not be fetched from the OCI catalog; check network/catalog availability "
                    "or use --pricing-source aws-regional."
                )
    result = {
        "region_assumption": pricing.region,
        "region_assumption_source": assumed_region_source,
        "recommendation_summary": recommendation_summary,
        "catalog_publication_date": (
            next(iter(publication_dates)) if len(publication_dates) == 1
            else pricing.catalog_published_at if not publication_dates else None
        ),
        "pricing_source": pricing.source_name,
        "assumptions": [
            f"The region {pricing.region} ({assumed_region_source}) is assumed when no resource or provider region is specified"
            + ("; it is also applied to provider regions that cannot be resolved." if assume_unresolved_region else "."),
            "Only supported static expressions, local Terraform modules and local Terragrunt inputs are resolved.",
            "Environment variables, explicit variable files, Terraform state and workspaces are not read; defaults may be overridden at runtime.",
            "Hourly charges assume 730 hours per month. Estimates are not actual spend.",
        ],
        "warnings": warnings,
        "cost_completeness": static_completeness(resources),
        "resources": resources,
    }
    if usage_profile is not None:
        profiles = [row["usage_profile"] for row in resources if "usage_profile" in row]
        result["usage_profile"] = {
            "name": usage_profile,
            "calculated": sum(item["status"] == "scenario" for item in profiles),
            "unavailable": sum(item["status"] == "unavailable" for item in profiles),
            "notice": (
                "Profiles are illustrative, not measured usage. Profile amounts are separate from the known "
                "subtotal and can overlap with it; they do not make an estimate complete."
            ),
        }
    return result

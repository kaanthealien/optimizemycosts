"""Attach comparable AWS catalog-price estimates to explicit alternatives.

These are On-Demand price comparisons, not measurements of actual account
spend or workload utilization. Unknown prices remain unset.
"""

from __future__ import annotations

import re

from optimizemycosts.models import Category, Currency, Finding
from optimizemycosts.pricing.aws import AWSPricing, CatalogPrice
from optimizemycosts.scanner.terraform import _opensearch_data_nodes, _redshift_node_count


def _monthly_plan_price(
    pricing: AWSPricing,
    resource_type: str,
    values: dict,
    region: str,
) -> tuple[float | None, CatalogPrice | None, int | None]:
    if resource_type == "aws_instance":
        instance_type = values.get("instance_type")
        if not instance_type:
            return None, None, None
        quote_method = getattr(pricing, "on_demand_hourly_quote", None)
        if callable(quote_method):
            quote = quote_method(instance_type, region)
            return (
                round(quote.amount * 730, 2) if quote and quote.currency == "USD" else None,
                quote,
                730,
            )
        return pricing.on_demand_monthly(instance_type), None, 730

    if resource_type == "aws_db_instance":
        instance_class = values.get("instance_class")
        engine = values.get("engine")
        multi_az = values.get("multi_az")
        if not instance_class or not engine or multi_az is None:
            return None, None, None
        quote_method = getattr(pricing, "rds_on_demand_hourly_quote", None)
        if callable(quote_method):
            quote = quote_method(
                instance_class,
                region,
                multi_az=multi_az,
                engine=engine,
            )
            return (
                round(quote.amount * 730, 2) if quote and quote.currency == "USD" else None,
                quote,
                730,
            )
        return (
            pricing.rds_on_demand_monthly(
                instance_class,
                region,
                multi_az=multi_az,
                engine=engine,
            ),
            None,
            730,
        )

    if resource_type == "aws_redshift_cluster":
        node_type = values.get("node_type")
        node_count = _redshift_node_count(values)
        if (
            not isinstance(node_type, str)
            or not re.fullmatch(r"[a-z0-9]+\.[a-z0-9]+", node_type)
            or node_count is None
        ):
            return None, None, None
        quote = pricing.redshift_node_hourly_quote(node_type, region)
        quantity = 730 * node_count
        return (
            round(quote.amount * quantity, 2) if quote and quote.currency == "USD" else None,
            quote,
            quantity,
        )

    if resource_type == "aws_opensearch_domain":
        node_type, node_count = _opensearch_data_nodes(values)
        if node_type is None or node_count is None:
            return None, None, None
        quote = pricing.opensearch_node_hourly_quote(node_type, region)
        quantity = 730 * node_count
        return (
            round(quote.amount * quantity, 2) if quote and quote.currency == "USD" else None,
            quote,
            quantity,
        )

    if resource_type == "aws_elasticache_replication_group":
        node_type = values.get("node_type")
        engine = values.get("engine")
        node_count = values.get("num_cache_clusters")
        if not node_type or not engine:
            return None, None, None
        try:
            node_count = int(node_count)
        except (TypeError, ValueError):
            return None, None, None
        if node_count <= 0:
            return None, None, None
        quote_method = getattr(pricing, "elasticache_on_demand_hourly_quote", None)
        if not callable(quote_method):
            return None, None, None
        quote = quote_method(node_type, engine, region)
        return (
            round(quote.amount * 730 * node_count, 2)
            if quote and quote.currency == "USD"
            else None,
            quote,
            730 * node_count,
        )

    if resource_type == "aws_ecs_task_definition":
        cpu_units = values.get("cpu_units")
        memory_mib = values.get("memory_mib")
        architecture = values.get("architecture", "X86_64")
        if not cpu_units or not memory_mib:
            return None, None, None
        quote_method = getattr(pricing, "fargate_hourly_quote", None)
        if not callable(quote_method):
            return None, None, None
        quote = quote_method(cpu_units, memory_mib, architecture, region)
        return (
            round(quote.amount * 730, 2)
            if quote and quote.currency == "USD"
            else None,
            quote,
            730,
        )

    if resource_type == "aws_ebs_volume":
        quote_method = getattr(pricing, "ebs_storage_quote", None)
        price_method = getattr(pricing, "ebs_storage_monthly", None)
        if callable(quote_method) and callable(price_method):
            volume_type = values.get("type")
            size = values.get("size")
            try:
                size_gib = int(size)
                iops = int(values["iops"]) if values.get("iops") is not None else None
                throughput = (
                    int(values["throughput"])
                    if values.get("throughput") is not None
                    else None
                )
            except (TypeError, ValueError):
                return None, None, None
            price = price_method(
                volume_type,
                size_gib,
                region,
                iops=iops,
                throughput=throughput,
            )
            quote = quote_method(volume_type, region) if price is not None else None
            return price, quote, size_gib

    if resource_type == "aws_nat_gateway":
        quote_method = getattr(pricing, "nat_gateway_hourly_quote", None)
        if callable(quote_method):
            quote = quote_method(region)
            return (
                round(quote.amount * 730, 2) if quote and quote.currency == "USD" else None,
                quote,
                730,
            )

    if resource_type == "aws_lb":
        lb_type = values.get("load_balancer_type")
        quote_method = getattr(pricing, "load_balancer_hourly_quote", None)
        if lb_type not in ("application", "network") or not callable(quote_method):
            return None, None, None
        quote = quote_method(lb_type, region)
        return (
            round(quote.amount * 730, 2) if quote and quote.currency == "USD" else None,
            quote,
            730,
        )

    if resource_type == "aws_eip":
        if values.get("customer_owned_ipv4_pool"):
            return 0.0, None, 730
        public_pool = values.get("public_ipv4_pool")
        if public_pool not in ("", "amazon"):
            return None, None, None
        quote_method = getattr(pricing, "public_ipv4_hourly_quote", None)
        if not callable(quote_method):
            return None, None, None
        quote = quote_method(region)
        return (
            round(quote.amount * 730, 2) if quote and quote.currency == "USD" else None,
            quote,
            730,
        )

    return None, None, None


def _quote_metadata(
    quote: CatalogPrice | None,
    quantity: int | None,
    monthly_cost: float | None,
) -> dict | None:
    if quote is None:
        return None
    return {
        "sku": quote.sku,
        "currency": quote.currency,
        "unit_price": quote.amount,
        "unit": quote.unit,
        "effective_date": quote.effective_date,
        "catalog_publication_date": quote.catalog_publication_date,
        "source": quote.source,
        "quantity": quantity,
        "estimated_monthly_usd": monthly_cost,
    }


def _record_plan_pricing(
    finding: Finding,
    pricing: AWSPricing,
    region: str | None,
    before: dict | None,
    after: dict | None,
    before_price: float | None,
    after_price: float | None,
    before_quote: CatalogPrice | None,
    after_quote: CatalogPrice | None,
    before_quantity: int | None,
    after_quantity: int | None,
) -> None:
    quote_dates = {
        quote.catalog_publication_date
        for quote in (before_quote, after_quote)
        if quote is not None and quote.catalog_publication_date
    }
    finding.meta["catalog_pricing"] = {
        "source": getattr(pricing, "source_name", "AWS Price List Query API"),
        "catalog_publication_date": (
            next(iter(quote_dates)) if len(quote_dates) == 1
            else getattr(pricing, "catalog_published_at", None) if not quote_dates else None
        ),
        "region": region,
        "queried_at": (
            checked_at.isoformat()
            if (checked_at := getattr(pricing, "pricing_checked_at", None))
            else None
        ),
        "before": (
            {"resource_present": False, "estimated_monthly_usd": 0.0}
            if before is None
            else _quote_metadata(before_quote, before_quantity, before_price)
        ),
        "after": (
            {"resource_present": False, "estimated_monthly_usd": 0.0}
            if after is None
            else _quote_metadata(after_quote, after_quantity, after_price)
        ),
    }


def _record_recommendation_pricing(
    finding: Finding,
    pricing: AWSPricing,
    region: str,
    current: float | None,
    alternative: float | None,
    current_quote: CatalogPrice | None,
    alternative_quote: CatalogPrice | None,
) -> None:
    if current_quote is None and alternative_quote is None:
        return
    checked_at = getattr(pricing, "pricing_checked_at", None)
    finding.meta["catalog_pricing"] = {
        "source": getattr(pricing, "source_name", "AWS Price List Query API"),
        "catalog_publication_date": getattr(pricing, "catalog_published_at", None),
        "region": region,
        "queried_at": checked_at.isoformat() if checked_at else None,
        "current": _quote_metadata(current_quote, 730, current),
        "alternative": _quote_metadata(alternative_quote, 730, alternative),
    }


def _fargate_service_plan_price(
    pricing: AWSPricing,
    task: Finding | None,
    side: str,
    count: int | None,
    launch_type: str | None,
    region: str | None,
) -> tuple[float | None, CatalogPrice | None, int | None]:
    if task is None or count is None or launch_type != "FARGATE" or region is None:
        return None, None, None
    cpu = task.meta.get(f"{side}_ecs_cpu_units")
    memory = task.meta.get(f"{side}_ecs_memory_mib")
    architecture = task.meta.get(f"{side}_ecs_architecture")
    quote_method = getattr(pricing, "fargate_hourly_quote", None)
    if not cpu or not memory or not architecture or not callable(quote_method):
        return None, None, None
    quote = quote_method(cpu, memory, architecture, region)
    if quote is None or quote.currency != "USD" or quote.unit != "Hrs":
        return None, None, None
    quantity = count * 730
    return round(quote.amount * quantity, 2), quote, quantity


def enrich_findings(findings: list[Finding], pricing: AWSPricing) -> bool:
    """Fill current/optimized costs in place. Returns whether pricing was used."""
    if not pricing.available():
        return False

    for f in findings:
        instance_type = f.meta.get("instance_type") if f.meta else None
        alt = f.meta.get("alternative") if f.meta else None

        if (
            f.category == Category.COST_CHANGE
            and f.resource_type == "aws_ecs_service"
            and f.meta.get("plan_change")
        ):
            source_id = f.meta.get("plan_source_id")
            candidates = [
                candidate for candidate in findings
                if source_id is not None
                and candidate.resource_type == "aws_ecs_task_definition"
                and candidate.meta.get("plan_source_id") == source_id
            ]
            before_exists = f.meta["before_exists"]
            after_exists = f.meta["after_exists"]
            before_region = f.meta.get("before_ecs_region") if before_exists else None
            after_region = f.meta.get("after_ecs_region") if after_exists else None
            before_reference = f.meta.get("before_ecs_task_definition")
            after_reference = f.meta.get("after_ecs_task_definition")
            before_tasks = [
                candidate for candidate in candidates
                if isinstance(before_reference, str)
                and before_reference == candidate.meta.get("before_ecs_arn")
                and before_region is not None
                and before_region == candidate.meta.get("before_ecs_region")
            ]
            after_tasks = [
                candidate for candidate in candidates
                if isinstance(after_reference, str)
                and after_reference == candidate.meta.get("after_ecs_arn")
                and after_region is not None
                and after_region == candidate.meta.get("after_ecs_region")
            ]
            before_price, before_quote, before_quantity = _fargate_service_plan_price(
                pricing, before_tasks[0] if len(before_tasks) == 1 else None,
                "before", f.meta.get("before_ecs_desired_count"),
                f.meta.get("before_ecs_launch_type"), before_region,
            ) if before_exists else (0.0, None, None)
            after_price, after_quote, after_quantity = _fargate_service_plan_price(
                pricing, after_tasks[0] if len(after_tasks) == 1 else None,
                "after", f.meta.get("after_ecs_desired_count"),
                f.meta.get("after_ecs_launch_type"), after_region,
            ) if after_exists else (0.0, None, None)

            f.current_monthly_cost = before_price
            f.optimized_monthly_cost = after_price
            f.current_currency = Currency.USD
            regions = {value for value in (before_region, after_region) if value is not None}
            common_region = next(iter(regions)) if len(regions) == 1 else None
            _record_plan_pricing(
                f, pricing, common_region, {} if before_exists else None,
                {} if after_exists else None, before_price, after_price,
                before_quote, after_quote, before_quantity, after_quantity,
            )
            for side, side_region in (("before", before_region), ("after", after_region)):
                details = f.meta["catalog_pricing"][side]
                if details is not None and side_region is not None:
                    details["region"] = side_region
            continue

        if f.category == Category.COST_CHANGE and f.meta.get("plan_change"):
            region = f.region or pricing.region
            before_exists = f.meta["before_exists"]
            after_exists = f.meta["after_exists"]
            before_values = (
                {
                    "instance_type": f.meta.get("before_instance_type"),
                    "instance_class": f.meta.get("before_instance_type"),
                    "engine": f.meta.get("engine_before"),
                    "multi_az": f.meta.get("multi_az_before"),
                }
                if before_exists
                else None
            )
            after_values = (
                {
                    "instance_type": f.meta.get("after_instance_type"),
                    "instance_class": f.meta.get("after_instance_type"),
                    "engine": f.meta.get("engine_after"),
                    "multi_az": f.meta.get("multi_az_after"),
                }
                if after_exists
                else None
            )
            if f.resource_type == "aws_ebs_volume":
                if before_values is not None:
                    before_values.update(
                        {
                            "type": f.meta.get("before_volume_type"),
                            "size": f.meta.get("before_size_gib"),
                            "iops": f.meta.get("before_iops"),
                            "throughput": f.meta.get("before_throughput"),
                        }
                    )
                if after_values is not None:
                    after_values.update(
                        {
                            "type": f.meta.get("after_volume_type"),
                            "size": f.meta.get("after_size_gib"),
                            "iops": f.meta.get("after_iops"),
                            "throughput": f.meta.get("after_throughput"),
                        }
                    )
            elif f.resource_type == "aws_nat_gateway":
                before_values = {} if before_exists else None
                after_values = {} if after_exists else None
            elif f.resource_type == "aws_lb":
                if before_values is not None:
                    before_values["load_balancer_type"] = f.meta.get("before_lb_type")
                if after_values is not None:
                    after_values["load_balancer_type"] = f.meta.get("after_lb_type")
            elif f.resource_type == "aws_elasticache_replication_group":
                if before_values is not None:
                    before_values.update(
                        {
                            "node_type": f.meta.get("before_cache_node_type"),
                            "engine": f.meta.get("engine_before"),
                            "num_cache_clusters": f.meta.get(
                                "before_cache_node_count"
                            ),
                            "cluster_mode_enabled": f.meta.get(
                                "before_cluster_mode_enabled"
                            ),
                        }
                    )
                if after_values is not None:
                    after_values.update(
                        {
                            "node_type": f.meta.get("after_cache_node_type"),
                            "engine": f.meta.get("engine_after"),
                            "num_cache_clusters": f.meta.get(
                                "after_cache_node_count"
                            ),
                            "cluster_mode_enabled": f.meta.get(
                                "after_cluster_mode_enabled"
                            ),
                        }
                    )
            elif f.resource_type == "aws_redshift_cluster":
                if before_values is not None:
                    before_values.update(f.meta["before_redshift_values"])
                if after_values is not None:
                    after_values.update(f.meta["after_redshift_values"])
            elif f.resource_type == "aws_opensearch_domain":
                if before_values is not None:
                    before_values["cluster_config"] = f.meta["before_opensearch_config"]
                if after_values is not None:
                    after_values["cluster_config"] = f.meta["after_opensearch_config"]
            elif f.resource_type == "aws_ecs_task_definition":
                if before_values is not None:
                    before_values.update(
                        {
                            "cpu_units": f.meta.get("before_ecs_cpu_units"),
                            "memory_mib": f.meta.get("before_ecs_memory_mib"),
                            "architecture": f.meta.get("before_ecs_architecture"),
                        }
                    )
                if after_values is not None:
                    after_values.update(
                        {
                            "cpu_units": f.meta.get("after_ecs_cpu_units"),
                            "memory_mib": f.meta.get("after_ecs_memory_mib"),
                            "architecture": f.meta.get("after_ecs_architecture"),
                        }
                    )
            elif f.resource_type == "aws_eip":
                if before_values is not None:
                    before_values.update(
                        {
                            "public_ipv4_pool": f.meta.get(
                                "before_public_ipv4_pool"
                            ),
                            "customer_owned_ipv4_pool": f.meta.get(
                                "before_customer_owned_ipv4_pool"
                            ),
                        }
                    )
                if after_values is not None:
                    after_values.update(
                        {
                            "public_ipv4_pool": f.meta.get(
                                "after_public_ipv4_pool"
                            ),
                            "customer_owned_ipv4_pool": f.meta.get(
                                "after_customer_owned_ipv4_pool"
                            ),
                        }
                    )
                if after_values is not None:
                    after_values.update(
                        {
                            "cpu_units": f.meta.get("after_ecs_cpu_units"),
                            "memory_mib": f.meta.get("after_ecs_memory_mib"),
                            "architecture": f.meta.get("after_ecs_architecture"),
                        }
                    )

            before_price, before_quote, before_quantity = (
                _monthly_plan_price(pricing, f.resource_type, before_values, region)
                if before_values is not None
                else (0.0, None, None)
            )
            after_price, after_quote, after_quantity = (
                _monthly_plan_price(pricing, f.resource_type, after_values, region)
                if after_values is not None
                else (0.0, None, None)
            )

            f.current_monthly_cost = before_price
            f.optimized_monthly_cost = after_price
            f.current_currency = Currency.USD
            _record_plan_pricing(
                f,
                pricing,
                region,
                before_values,
                after_values,
                before_price,
                after_price,
                before_quote,
                after_quote,
                before_quantity,
                after_quantity,
            )
            continue

        if f.category == Category.OVER_PROVISIONING and instance_type:
            region = f.region or getattr(pricing, "region", "")
            if f.resource_type == "aws_db_instance":
                multi_az = bool(f.meta.get("multi_az"))
                engine = f.meta.get("engine")
                current, current_quote, _ = _monthly_plan_price(
                    pricing,
                    "aws_db_instance",
                    {
                        "instance_class": instance_type,
                        "multi_az": multi_az,
                        "engine": engine,
                    },
                    region,
                )
                f.current_monthly_cost = current
                f.current_currency = Currency.USD
                if alt:
                    alternative, alternative_quote, _ = _monthly_plan_price(
                        pricing,
                        "aws_db_instance",
                        {
                            "instance_class": alt,
                            "multi_az": multi_az,
                            "engine": engine,
                        },
                        region,
                    )
                    f.optimized_monthly_cost = alternative
                elif multi_az:
                    alternative, alternative_quote, _ = _monthly_plan_price(
                        pricing,
                        "aws_db_instance",
                        {
                            "instance_class": instance_type,
                            "multi_az": False,
                            "engine": engine,
                        },
                        region,
                    )
                    f.optimized_monthly_cost = alternative
                else:
                    alternative = None
                    alternative_quote = None
                _record_recommendation_pricing(
                    f,
                    pricing,
                    region,
                    current,
                    f.optimized_monthly_cost,
                    current_quote,
                    alternative_quote,
                )
            else:
                current, current_quote, _ = _monthly_plan_price(
                    pricing,
                    "aws_instance",
                    {"instance_type": instance_type},
                    region,
                )
                f.current_monthly_cost = current
                f.current_currency = Currency.USD
                if alt:
                    alternative, alternative_quote, _ = _monthly_plan_price(
                        pricing, "aws_instance", {"instance_type": alt}, region
                    )
                    f.optimized_monthly_cost = alternative
                else:
                    alternative = None
                    alternative_quote = None
                _record_recommendation_pricing(
                    f,
                    pricing,
                    region,
                    current,
                    f.optimized_monthly_cost,
                    current_quote,
                    alternative_quote,
                )

    return True

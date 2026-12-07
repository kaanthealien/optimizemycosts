"""Attach comparable AWS catalog-price estimates to explicit alternatives.

These are On-Demand price comparisons, not measurements of actual account
spend or workload utilization. Unknown prices remain unset.
"""

from __future__ import annotations

import re

from optimizemycosts.pricing.model_validation import EXCLUDED_COMPONENTS
from optimizemycosts.report.completeness import OPERATING_SYSTEM_EFFECT
from optimizemycosts.pricing.price_guards import GUARDS, guard_violation
from optimizemycosts.models import Category, Currency, Finding
from optimizemycosts.pricing.aurora import aurora_instance_price
from optimizemycosts.pricing.aws import AWSPricing, CatalogPrice
from optimizemycosts.scanner.terraform import _opensearch_node_roles, _redshift_node_count


FIXED_FEE_RESOURCES = frozenset({
    "aws_kms_key", "aws_secretsmanager_secret", "aws_cloudwatch_metric_alarm",
    "aws_cloudwatch_composite_alarm", "aws_cloudwatch_dashboard",
    "aws_route53_zone", "aws_route53_health_check", "aws_route53profiles_profile", "aws_wafv2_web_acl",
    "aws_dynamodb_table", "aws_elasticache_cluster", "aws_mq_broker", "aws_autoscaling_group",
    "aws_vpc_endpoint", "aws_vpn_connection", "aws_ec2_transit_gateway_vpc_attachment",
})
_HIGH_RESOLUTION_PERIODS = frozenset({10, 20, 30})


def _fixed_fee_price(
    pricing: AWSPricing, resource_type: str, values: dict, region: str,
) -> tuple[float | None, CatalogPrice | None, int | None]:
    """Monthly (or hourly x 730) fixed fees; guards have already excluded unmodeled variants."""
    quote_method = getattr(pricing, "fixed_fee_quote", None)
    if not callable(quote_method):
        return None, None, None
    quantity = 1
    if resource_type == "aws_kms_key":
        kind = "kms_key"
    elif resource_type == "aws_secretsmanager_secret":
        kind = "secretsmanager_secret"
    elif resource_type == "aws_cloudwatch_metric_alarm":
        period = values.get("period")
        # A single-metric alarm needs a metric name; its value does not change the price.
        if values.get("metric_name") in (None, "") or type(period) is not int:
            return None, None, None
        if period >= 60 and period % 60 == 0:
            kind = "cloudwatch_alarm_standard"
        elif period in _HIGH_RESOLUTION_PERIODS:
            kind = "cloudwatch_alarm_high_resolution"
        else:
            return None, None, None
    elif resource_type == "aws_cloudwatch_composite_alarm":
        kind = "cloudwatch_alarm_composite"
    elif resource_type == "aws_cloudwatch_dashboard":
        kind = "cloudwatch_dashboard"
    elif resource_type == "aws_route53_zone":
        kind = "route53_hosted_zone"
    elif resource_type == "aws_route53_health_check":
        if values.get("type") not in ("CALCULATED", "CLOUDWATCH_METRIC"):
            return None, None, None
        kind = "route53_health_check_aws"
    elif resource_type == "aws_route53profiles_profile":
        kind, quantity = "route53_profile", 730
    elif resource_type == "aws_wafv2_web_acl":
        scope = values.get("scope")
        if scope == "REGIONAL":
            kind = "wafv2_web_acl"
        elif scope == "CLOUDFRONT":
            kind = "wafv2_web_acl_global"
        else:
            return None, None, None
    elif resource_type == "aws_dynamodb_table":
        rcu, wcu = values.get("read_capacity"), values.get("write_capacity")
        if (
            values.get("billing_mode") != "PROVISIONED"
            or values.get("table_class") != "STANDARD"
            or type(rcu) is not int or rcu < 1
            or type(wcu) is not int or wcu < 1
        ):
            return None, None, None
        rcu_quote = quote_method("dynamodb_provisioned_rcu", region)
        wcu_quote = quote_method("dynamodb_provisioned_wcu", region)
        if (
            rcu_quote is None or wcu_quote is None
            or rcu_quote.currency != "USD" or wcu_quote.currency != "USD"
        ):
            return None, None, None
        return round((rcu_quote.amount * rcu + wcu_quote.amount * wcu) * 730, 2), wcu_quote, 730 * wcu
    elif resource_type == "aws_elasticache_cluster":
        node_type, engine = values.get("node_type"), values.get("engine")
        nodes = values.get("num_cache_nodes")
        if (
            not isinstance(node_type, str) or not isinstance(engine, str)
            or type(nodes) is not int or nodes < 1
        ):
            return None, None, None
        ec_method = getattr(pricing, "elasticache_on_demand_hourly_quote", None)
        if not callable(ec_method):
            return None, None, None
        ec_quote = ec_method(node_type, engine.lower(), region)
        if ec_quote is None or ec_quote.currency != "USD":
            return None, None, None
        return round(ec_quote.amount * 730 * nodes, 2), ec_quote, 730 * nodes
    elif resource_type == "aws_mq_broker":
        host_type, engine = values.get("host_instance_type"), values.get("engine_type")
        mode = values.get("deployment_mode")
        if not isinstance(host_type, str) or not isinstance(engine, str) or not isinstance(mode, str):
            return None, None, None
        mq_method = getattr(pricing, "mq_broker_hourly_quote", None)
        if not callable(mq_method):
            return None, None, None
        mq_quote = mq_method(host_type, engine, mode, region)
        if mq_quote is None or mq_quote.currency != "USD":
            return None, None, None
        return round(mq_quote.amount * 730, 2), mq_quote, 730
    elif resource_type == "aws_autoscaling_group":
        instance_type = values.get("instance_type")
        capacity = values.get("desired_capacity")
        if (
            not isinstance(instance_type, str) or type(capacity) is not int or capacity < 1
            or getattr(pricing, "assumed_operating_system", "linux") != "linux"
        ):
            return None, None, None
        ec2_method = getattr(pricing, "on_demand_hourly_quote", None)
        if not callable(ec2_method):
            return None, None, None
        ec2_quote = ec2_method(instance_type, region)
        if ec2_quote is None or ec2_quote.currency != "USD":
            return None, None, None
        return round(ec2_quote.amount * 730 * capacity, 2), ec2_quote, 730 * capacity
    elif resource_type == "aws_vpc_endpoint":
        subnets = values.get("subnet_ids")
        # One network interface per subnet (Availability Zone); the subnet IDs need not be resolved.
        if values.get("vpc_endpoint_type") != "Interface" or not isinstance(subnets, list) or not subnets:
            return None, None, None
        kind, quantity = "vpc_interface_endpoint", 730 * len(subnets)
    elif resource_type == "aws_vpn_connection":
        if values.get("type") != "ipsec.1":
            return None, None, None
        kind, quantity = "vpn_connection", 730
    elif resource_type == "aws_ec2_transit_gateway_vpc_attachment":
        kind, quantity = "transit_gateway_vpc_attachment", 730
    else:
        return None, None, None
    quote = quote_method(kind, region)
    if quote is None or quote.currency != "USD":
        return None, None, None
    return round(quote.amount * quantity, 2), quote, quantity


def _fixed_fee_plan_values(stored: dict | None) -> dict:
    """Rebuild pricing values from the plan scanner's record; subnet IDs were reduced to a count."""
    values = dict(stored or {})
    count = values.pop("subnet_count", None)
    if "vpc_endpoint_type" in values:
        values["subnet_ids"] = [None] * count if isinstance(count, int) and count > 0 else None
    return values


def _monthly_plan_price(
    pricing: AWSPricing,
    resource_type: str,
    values: dict,
    region: str,
) -> tuple[float | None, CatalogPrice | None, int | None]:
    if resource_type in GUARDS and guard_violation(resource_type, values) is not None:
        return None, None, None
    if resource_type in FIXED_FEE_RESOURCES:
        return _fixed_fee_price(pricing, resource_type, values, region)
    if resource_type == "aws_rds_cluster_instance":
        return aurora_instance_price(pricing, values, region)
    if resource_type == "aws_instance":
        instance_type = values.get("instance_type")
        if not instance_type:
            return None, None, None
        # The AMI does not reveal the operating system, so the OS is an explicit, reported assumption.
        if getattr(pricing, "assumed_operating_system", "linux") != "linux":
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
        # A string such as an unresolved "${var.multi_az}" is truthy; only a real boolean is a deployment mode.
        if not instance_class or not engine or not isinstance(multi_az, bool):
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
        roles = values["node_roles"] if "node_roles" in values else _opensearch_node_roles(values)
        if not roles:
            return None, None, None
        quotes = []
        for node_type, node_count in roles:
            quote = pricing.opensearch_node_hourly_quote(node_type, region)
            if quote is None or quote.currency != "USD" or quote.unit != "Hrs":
                return None, None, None
            quotes.append((quote, node_count))
        # Data and dedicated main nodes share one price table; combine them into a domain hourly rate.
        hourly = sum(quote.amount * node_count for quote, node_count in quotes)
        first = quotes[0][0]
        combined = CatalogPrice(
            amount=hourly, currency="USD", unit="Hrs",
            effective_date=max((q.effective_date for q, _ in quotes if q.effective_date), default=None),
            description="OpenSearch data and dedicated main nodes",
            sku=",".join(dict.fromkeys(q.sku for q, _ in quotes)),
            source=first.source, catalog_publication_date=first.catalog_publication_date,
        )
        return round(hourly * 730, 2), combined, 730

    if resource_type == "aws_elasticache_replication_group":
        node_type = values.get("node_type")
        engine = values.get("engine")
        node_count = values.get("num_cache_clusters")
        # A replication group runs redis or valkey (provider docs); memcached belongs to aws_elasticache_cluster.
        if not node_type or engine not in ("redis", "valkey"):
            return None, None, None
        if isinstance(node_count, bool) or not isinstance(node_count, int) or node_count <= 0:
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
            # Exact API names only; Terraform never normalizes case, and other types are not modeled.
            if volume_type not in ("gp2", "gp3"):
                return None, None, None
            if (
                isinstance(size, bool) or not isinstance(size, (int, float))
                or size != int(size) or size <= 0
            ):
                return None, None, None
            size_gib = int(size)
            iops, throughput = values.get("iops"), values.get("throughput")
            if volume_type == "gp3":
                if (
                    isinstance(iops, bool) or isinstance(throughput, bool)
                    or not isinstance(iops, (int, float)) or not isinstance(throughput, (int, float))
                    or iops != int(iops) or throughput != int(throughput)
                    or iops < 3000 or throughput < 125
                ):
                    return None, None, None
            iops = int(iops) if volume_type == "gp3" else None
            throughput = int(throughput) if volume_type == "gp3" else None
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
        if values.get("connectivity_type", "public") != "public" or values.get("availability_mode", "zonal") != "zonal":
            return None, None, None
        quote_method = getattr(pricing, "nat_gateway_hourly_quote", None)
        if callable(quote_method):
            quote = quote_method(region)
            return (
                round(quote.amount * 730, 2) if quote and quote.currency == "USD" and quote.unit == "Hrs" else None,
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
    if finding.resource_type == "aws_instance" and (
        before_price is not None or after_price is not None
    ) and getattr(pricing, "assumed_operating_system", "linux") is not None:
        finding.meta["applied_assumptions"] = [{
            "id": "operating_system",
            "value": getattr(pricing, "assumed_operating_system", "linux"),
            "source": getattr(pricing, "assumed_operating_system_source", "default"),
            "effect": OPERATING_SYSTEM_EFFECT,
        }]
    if finding.resource_type in EXCLUDED_COMPONENTS:
        # Components that are not part of the price above, never zero.
        finding.meta["excluded_components"] = EXCLUDED_COMPONENTS[finding.resource_type]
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
    task: dict | None,
    count: int | None,
    launch_type: str | None,
    region: str | None,
) -> tuple[float | None, CatalogPrice | None, int | None]:
    if task is None or count is None or launch_type != "FARGATE" or region is None:
        return None, None, None
    cpu = task.get("cpu_units")
    memory = task.get("memory_mib")
    architecture = task.get("architecture")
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
            before_exists = f.meta["before_exists"]
            after_exists = f.meta["after_exists"]
            before_region = f.meta.get("before_ecs_region") if before_exists else None
            after_region = f.meta.get("after_ecs_region") if after_exists else None
            before_price, before_quote, before_quantity = _fargate_service_plan_price(
                pricing, f.meta.get("before_ecs_task_match"),
                f.meta.get("before_ecs_desired_count"),
                f.meta.get("before_ecs_launch_type"), before_region,
            ) if before_exists else (0.0, None, None)
            after_price, after_quote, after_quantity = _fargate_service_plan_price(
                pricing, f.meta.get("after_ecs_task_match"),
                f.meta.get("after_ecs_desired_count"),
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
                before_values = f.meta["before_nat_values"] if before_exists else None
                after_values = f.meta["after_nat_values"] if after_exists else None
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
                    before_values["node_roles"] = f.meta.get("before_opensearch_roles")
                if after_values is not None:
                    after_values["cluster_config"] = f.meta["after_opensearch_config"]
                    after_values["node_roles"] = f.meta.get("after_opensearch_roles")
            elif f.resource_type == "aws_rds_cluster_instance":
                for side, side_values in (("before", before_values), ("after", after_values)):
                    if side_values is not None:
                        side_values["storage_tier"] = f.meta.get(f"{side}_aurora_tier")
            elif f.resource_type in FIXED_FEE_RESOURCES:
                for side, side_values in (("before", before_values), ("after", after_values)):
                    if side_values is not None:
                        side_values.update(_fixed_fee_plan_values(f.meta.get(f"{side}_fixed_fee_values")))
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

            # Price-affecting arguments the plan scanner recorded for this resource type; the guard
            # table decides whether they make the price unknown.
            if before_values is not None:
                before_values.update(f.meta.get("before_blockers") or {})
            if after_values is not None:
                after_values.update(f.meta.get("after_blockers") or {})
            before_region = f.meta.get("before_region") or region
            after_region = f.meta.get("after_region") or region
            # A configured but unknown resource region cannot be priced in the default region.
            before_price, before_quote, before_quantity = (
                (None, None, None)
                if before_values is not None and f.meta.get("before_region_unknown")
                else _monthly_plan_price(pricing, f.resource_type, before_values, before_region)
                if before_values is not None
                else (0.0, None, None)
            )
            after_price, after_quote, after_quantity = (
                (None, None, None)
                if after_values is not None and f.meta.get("after_region_unknown")
                else _monthly_plan_price(pricing, f.resource_type, after_values, after_region)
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

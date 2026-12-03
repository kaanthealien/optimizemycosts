"""Cost recommendations for static estimates: a small catalogue of evidence-backed rules.

Three kinds of rule:

* ``price`` - an alternative configuration of the same resource is re-priced with the same model,
  values and catalog that priced the resource. It is recommended only when it is cheaper.
* ``conditional`` - a saving that is priced the same way but only applies under a condition the
  code suggests and cannot prove (for example a non-production environment). The evidence that
  triggered the rule is reported.
* ``configuration`` - a known cost pattern visible in the code whose saving depends on usage, so
  no amount is given.

Every recommendation carries limitations and an AWS documentation link. Nothing here changes the
estimate itself; a recommendation never turns an unknown price into a known one.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any, Callable

from optimizemycosts.config import GRAVITON_UPGRADES, RDS_GRAVITON_UPGRADES
from optimizemycosts.enrich import _fargate_service_plan_price, _monthly_plan_price
from optimizemycosts.scanner.terraform import _scalar

DOC_GRAVITON = "https://aws.amazon.com/ec2/graviton/"
DOC_EC2_PRICING = "https://aws.amazon.com/ec2/pricing/on-demand/"
DOC_RDS_PRICING = "https://aws.amazon.com/rds/pricing/"
DOC_ELASTICACHE_PRICING = "https://aws.amazon.com/elasticache/pricing/"
DOC_OPENSEARCH_PRICING = "https://aws.amazon.com/opensearch-service/pricing/"
DOC_EBS_PRICING = "https://aws.amazon.com/ebs/pricing/"
DOC_FARGATE_PRICING = "https://aws.amazon.com/fargate/pricing/"
DOC_LAMBDA_PRICING = "https://aws.amazon.com/lambda/pricing/"
DOC_VPC_PRICING = "https://aws.amazon.com/vpc/pricing/"
DOC_GATEWAY_ENDPOINTS = "https://docs.aws.amazon.com/vpc/latest/privatelink/gateway-endpoints.html"
DOC_LOG_RETENTION = (
    "https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/Working-with-log-groups-and-streams.html"
)

# Same-architecture current generations: no recompilation, only a price and instance check.
CURRENT_GENERATION = {"t2": ("t3",), "m4": ("m6i", "m5"), "c4": ("c6i", "c5"), "r4": ("r6i", "r5")}
ELASTICACHE_GRAVITON = {
    "cache.t2": ("cache.t4g",), "cache.t3": ("cache.t4g",),
    "cache.m4": ("cache.m7g", "cache.m6g"), "cache.m5": ("cache.m7g", "cache.m6g"),
    "cache.m6i": ("cache.m7g",),
    "cache.r4": ("cache.r7g", "cache.r6g"), "cache.r5": ("cache.r7g", "cache.r6g"),
    "cache.r6i": ("cache.r7g",),
}
OPENSEARCH_GRAVITON = {
    "t3": ("t4g",), "m5": ("m7g", "m6g"), "c5": ("c7g", "c6g"), "r5": ("r7g", "r6g"),
    "m6i": ("m7g",), "c6i": ("c7g",), "r6i": ("r7g",),
}

# Words in an address, unit path or Environment tag that suggest a non-production environment.
_NON_PRODUCTION = {
    "dev", "develop", "development", "test", "testing", "qa", "stage", "staging", "stg", "sandbox",
    "nonprod", "non-prod", "preprod", "pre-prod", "uat", "demo", "preview", "sbx",
}
# "live" is not a production hint: Terragrunt repositories commonly use live/ as the root directory.
_PRODUCTION = {"prod", "production", "prd"}
_ENVIRONMENT_TAGS = {"environment", "env", "stage", "tier"}
_TOKEN = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)?")


@dataclass
class Context:
    address: str
    resource_type: str
    attributes: dict
    row: dict
    count: int
    region: str
    pricing: Any
    values: dict | None  # the exact values the model priced (None when the row is not priced)


def non_production_evidence(address: str, attributes: dict) -> str | None:
    """Why the resource looks non-production, or None. Any production hint wins."""
    found: list[str] = []
    tokens = {t.lower() for t in _TOKEN.findall(address)}
    tags = attributes.get("tags")
    tags = _scalar(tags) if isinstance(tags, list) else tags
    if isinstance(tags, dict):
        for key, value in tags.items():
            value = _scalar(value)
            if str(_scalar(key)).lower() in _ENVIRONMENT_TAGS and isinstance(value, str) and "${" not in value:
                tokens |= {t.lower() for t in _TOKEN.findall(value)}
                found.append(f"tag {_scalar(key)} = {value}")
    if tokens & _PRODUCTION:
        return None
    words = sorted(tokens & _NON_PRODUCTION)
    if not words:
        return None
    return f"'{words[0]}' in the address or Environment tag" if not found else f"{found[0]}"


def _quote_dict(quote, quantity: int) -> dict:
    return {
        "sku": quote.sku, "unit": quote.unit, "unit_price": quote.amount,
        "effective_date": quote.effective_date, "catalog_publication_date": quote.catalog_publication_date,
        "quantity": quantity,
    }


def _priced(
    ctx: Context, rule: str, kind: str, alternative: str, values: dict, message: str, limitations: str,
    documentation_url: str, evidence: str | None = None,
) -> dict | None:
    """Re-price ``values`` with the model that priced the row; keep it only when it is cheaper."""
    current = ctx.row.get("monthly_usd")
    if current is None or ctx.row.get("catalog_pricing") is None:
        return None
    price, quote, quantity = _monthly_plan_price(ctx.pricing, ctx.resource_type, values, ctx.region)
    if price is None or quote is None or quantity is None or quote.currency != "USD":
        return None
    if quote.unit != ctx.row["catalog_pricing"]["unit"]:
        return None
    monthly = round(quote.amount * quantity * ctx.count, 2)
    savings = round(current - monthly, 2)
    if savings <= 0:
        return None
    return _recommendation(
        rule, kind, alternative, message, limitations, documentation_url, monthly, savings,
        {**_quote_dict(quote, quantity * ctx.count), "estimated_monthly_usd": monthly}, evidence,
    )


def _recommendation(
    rule: str, kind: str, alternative: str, message: str, limitations: str, documentation_url: str,
    monthly: float | None = None, savings: float | None = None, catalog_pricing: dict | None = None,
    evidence: str | None = None,
) -> dict:
    result = {
        "id": rule, "kind": kind, "message": message, "alternative": alternative,
        "alternative_monthly_usd": monthly, "monthly_savings_usd": savings,
        "limitations": limitations, "documentation_url": documentation_url,
    }
    if catalog_pricing is not None:
        result["catalog_pricing"] = catalog_pricing
    if evidence is not None:
        result["evidence"] = evidence
    return result


def _cheapest(candidates: list[dict | None]) -> dict | None:
    priced = [c for c in candidates if c is not None]
    return min(priced, key=lambda c: c["alternative_monthly_usd"]) if priced else None


def _split_size(value: Any, prefix_parts: int) -> tuple[str, str] | None:
    """('db.m5', 'large') for ('db.m5.large', 2); None for anything that is not a literal type."""
    if not isinstance(value, str) or "${" in value:
        return None
    parts = value.split(".")
    if len(parts) < prefix_parts + 1:
        return None
    return ".".join(parts[:prefix_parts]), ".".join(parts[prefix_parts:])


# ---------------------------------------------------------------------------------------- rules


def _ec2_alternatives(ctx: Context) -> list[dict]:
    split = _split_size(ctx.values.get("instance_type"), 1)
    if split is None:
        return []
    family, size = split
    results = []
    graviton = GRAVITON_UPGRADES.get(family)
    if graviton:
        target = f"{graviton[0]}.{size}"
        results.append(_priced(
            ctx, "ec2-graviton", "price", target, {**ctx.values, "instance_type": target},
            f"Consider {target} (Graviton) instead of {ctx.values['instance_type']}.",
            "On-Demand Linux compute comparison only; the workload must run on arm64.",
            DOC_GRAVITON,
        ))
    targets = CURRENT_GENERATION.get(family, ())
    results.append(_cheapest([
        _priced(
            ctx, "ec2-current-generation", "price", f"{target}.{size}",
            {**ctx.values, "instance_type": f"{target}.{size}"},
            f"Consider the current-generation {target}.{size} instead of {ctx.values['instance_type']}.",
            "Same x86 architecture; verify the instance size, network and storage features.", DOC_EC2_PRICING,
        )
        for target in targets
    ]))
    return [r for r in results if r is not None]


def _rds_alternatives(ctx: Context) -> list[dict]:
    split = _split_size(ctx.values.get("instance_class"), 2)
    results = []
    if split is not None and split[0] in RDS_GRAVITON_UPGRADES:
        target = f"{RDS_GRAVITON_UPGRADES[split[0]][0]}.{split[1]}"
        results.append(_priced(
            ctx, "rds-graviton", "price", target, {**ctx.values, "instance_class": target},
            f"Consider {target} (Graviton) instead of {ctx.values['instance_class']}.",
            "Instance charge only; check that the engine version supports Graviton instances.", DOC_RDS_PRICING,
        ))
    evidence = non_production_evidence(ctx.address, ctx.attributes)
    if ctx.values.get("multi_az") is True and evidence is not None:
        results.append(_priced(
            ctx, "rds-non-production-multi-az", "conditional", "Single-AZ", {**ctx.values, "multi_az": False},
            "This looks like a non-production database; switching to Single-AZ removes the standby instance charge.",
            "Single-AZ has no standby for failover; keep Multi-AZ where availability matters.",
            DOC_RDS_PRICING, evidence,
        ))
    return [r for r in results if r is not None]


def _elasticache_alternatives(ctx: Context) -> list[dict]:
    split = _split_size(ctx.values.get("node_type"), 2)
    if split is None:
        return []
    best = _cheapest([
        _priced(
            ctx, "elasticache-graviton", "price", f"{target}.{split[1]}",
            {**ctx.values, "node_type": f"{target}.{split[1]}"},
            f"Consider {target}.{split[1]} (Graviton) instead of {ctx.values['node_type']}.",
            "Node-hours only; check engine version support and memory per node.", DOC_ELASTICACHE_PRICING,
        )
        for target in ELASTICACHE_GRAVITON.get(split[0], ())
    ])
    return [best] if best else []


def _opensearch_alternatives(ctx: Context) -> list[dict]:
    config = ctx.values.get("cluster_config")
    block = config[0] if isinstance(config, list) and len(config) == 1 else config
    if not isinstance(block, dict):
        return []
    current = _scalar(block.get("instance_type"))
    split = _split_size(current, 1)
    if split is None or not split[1].endswith(".search"):
        return []
    candidates = []
    for target in OPENSEARCH_GRAVITON.get(split[0], ()):
        alternative = f"{target}.{split[1]}"
        values = copy.deepcopy(ctx.values)
        target_block = values["cluster_config"][0] if isinstance(values["cluster_config"], list) else values["cluster_config"]
        target_block["instance_type"] = alternative
        candidates.append(_priced(
            ctx, "opensearch-graviton", "price", alternative, values,
            f"Consider {alternative} (Graviton) data nodes instead of {current}.",
            "Data-node hours only; check the OpenSearch version supports the instance type.",
            DOC_OPENSEARCH_PRICING,
        ))
    best = _cheapest(candidates)
    return [best] if best else []


def _ebs_alternatives(ctx: Context) -> list[dict]:
    volume_type = ctx.values.get("type")
    if volume_type == "gp2":
        result = _priced(
            ctx, "ebs-gp3", "price", "gp3",
            {"type": "gp3", "size": ctx.values.get("size"), "iops": 3000, "throughput": 125},
            "Consider gp3 instead of gp2.",
            "Storage-only comparison with gp3 baseline performance; verify IOPS, throughput, volume "
            "compatibility and additional performance charges.",
            DOC_EBS_PRICING,
        )
        return [result] if result else []
    return []


def _ebs_configuration(ctx: Context) -> list[dict]:
    if _scalar(ctx.attributes.get("type")) != "io1":
        return []
    return [_recommendation(
        "ebs-io1", "configuration", "gp3 or io2",
        "Consider gp3 if your workload fits within 16,000 IOPS and 1,000 MiB/s, or io2 if you need "
        "higher provisioned IOPS or higher durability than gp3.",
        "io1 is not priced here; verify IOPS, throughput, Multi-Attach and durability requirements "
        "before changing.", DOC_EBS_PRICING,
    )]


def _ecs_alternatives(ctx: Context) -> list[dict]:
    plan = ctx.row.get("_ecs")
    if not plan:
        return []
    task, tasks = plan
    if task.get("architecture") != "X86_64":
        return []
    price, quote, quantity = _fargate_service_plan_price(
        ctx.pricing, {**task, "architecture": "ARM64"}, tasks, "FARGATE", ctx.region,
    )
    current = ctx.row.get("monthly_usd")
    if price is None or quote is None or quantity is None or current is None or price >= current:
        return []
    return [_recommendation(
        "fargate-arm64", "price", "ARM64 (Graviton)",
        "Consider runtime_platform { cpu_architecture = \"ARM64\" } for this Fargate service.",
        "vCPU and memory only; every container image must be built for arm64.", DOC_FARGATE_PRICING,
        price, round(current - price, 2),
        {**_quote_dict(quote, quantity), "estimated_monthly_usd": price},
    )]


def _vpc_endpoint_alternatives(ctx: Context) -> list[dict]:
    service = _scalar(ctx.attributes.get("service_name"))
    current = ctx.row.get("monthly_usd")
    if not isinstance(service, str) or current is None:
        return []
    match = re.search(r"\.(s3|dynamodb)$", service)
    if match is None:
        return []
    return [_recommendation(
        f"vpc-endpoint-{match.group(1)}-gateway", "conditional", "Gateway endpoint",
        f"A gateway endpoint for {match.group(1)} has no charge; this interface endpoint costs "
        f"${current:.2f}/month in hours alone.",
        "Gateway endpoints serve only traffic from inside the VPC in the same Region; keep the interface "
        "endpoint for on-premises, peered-VPC or cross-Region access.",
        DOC_GATEWAY_ENDPOINTS, 0.0, current, None,
        f"service_name {service} uses vpc_endpoint_type = \"Interface\"",
    )]


def _log_group_configuration(ctx: Context) -> list[dict]:
    retention = _scalar(ctx.attributes.get("retention_in_days"))
    if retention not in (None, 0):
        return []
    return [_recommendation(
        "log-group-retention", "configuration", "retention_in_days",
        "No retention is set, so log data is kept indefinitely and storage grows every month.",
        "Choose a retention that meets audit and compliance needs; the saving depends on log volume.",
        DOC_LOG_RETENTION,
    )]


def _lambda_configuration(ctx: Context) -> list[dict]:
    architectures = ctx.attributes.get("architectures")
    values = architectures if isinstance(architectures, list) else [architectures] if architectures else []
    values = [_scalar(v) for v in values]
    if values not in ([], ["x86_64"]):
        return []
    return [_recommendation(
        "lambda-arm64", "configuration", "arm64",
        "x86_64 Lambda functions are billed at a higher GB-second rate than arm64 (Graviton).",
        "The code and its dependencies must support arm64; the saving depends on duration and memory.",
        DOC_LAMBDA_PRICING,
    )]


RULES: dict[str, tuple[Callable[[Context], list[dict]], ...]] = {
    "aws_instance": (_ec2_alternatives,),
    "aws_db_instance": (_rds_alternatives,),
    "aws_elasticache_replication_group": (_elasticache_alternatives,),
    "aws_opensearch_domain": (_opensearch_alternatives,),
    "aws_ebs_volume": (_ebs_alternatives, _ebs_configuration),
    "aws_ecs_service": (_ecs_alternatives,),
    "aws_vpc_endpoint": (_vpc_endpoint_alternatives,),
    "aws_cloudwatch_log_group": (_log_group_configuration,),
    "aws_lambda_function": (_lambda_configuration,),
}
# Rules that need a priced row; configuration rules also run on unknown rows.
_NEEDS_PRICE = {
    _ec2_alternatives, _rds_alternatives, _elasticache_alternatives, _opensearch_alternatives,
    _ebs_alternatives, _ecs_alternatives, _vpc_endpoint_alternatives,
}
# Rules that re-price the exact values the model used.
_NEEDS_VALUES = {
    _ec2_alternatives, _rds_alternatives, _elasticache_alternatives, _opensearch_alternatives, _ebs_alternatives,
}


def recommend(ctx: Context) -> list[dict]:
    results = []
    for rule in RULES.get(ctx.resource_type, ()):
        if rule in _NEEDS_PRICE and ctx.row.get("monthly_usd") is None:
            continue
        if rule in _NEEDS_VALUES and ctx.values is None:
            continue
        results.extend(rule(ctx))
    return results


def recommend_project(rows: list[dict]) -> None:
    """Rules that look at several resources: one NAT gateway per AZ in a non-production unit."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("resource_type") == "aws_nat_gateway" and row.get("status") == "partial":
            unit = row["address"].split("::")[0] if "::" in row["address"] else ""
            module = row["address"].rsplit("aws_nat_gateway", 1)[0]
            groups.setdefault(f"{unit}|{module}", []).append(row)
    for group in groups.values():
        gateways = sum(row["catalog_pricing"]["quantity"] // 730 for row in group if row.get("catalog_pricing"))
        evidence = next((e for e in (non_production_evidence(r["address"], r.get("_attributes", {})) for r in group) if e), None)
        if gateways < 2 or evidence is None:
            continue
        unit_monthly = round(group[0]["catalog_pricing"]["unit_price"] * 730, 2)
        savings = round(unit_monthly * (gateways - 1), 2)
        total = round(sum(row["monthly_usd"] for row in group), 2)
        group[0].setdefault("recommendations", []).append(_recommendation(
            "nat-single-non-production", "conditional", "One NAT gateway",
            f"{gateways} NAT gateways in what looks like a non-production environment; one shared "
            "gateway removes the fixed hourly charge of the others.",
            "A single NAT gateway is a single point of failure and adds cross-AZ data transfer charges; "
            "keep one per AZ where availability matters.",
            DOC_VPC_PRICING, round(total - savings, 2), savings, None, evidence,
        ))


def summarize_recommendations(rows: list[dict]) -> dict:
    """Totals per kind. Alternatives for one resource overlap, so only the largest saving per
    resource and kind is counted; conditional savings are kept apart from price-based ones."""
    totals = {"price": 0.0, "conditional": 0.0}
    count = configuration = 0
    for row in rows:
        best: dict[str, float] = {}
        for recommendation in row.get("recommendations", []):
            count += 1
            kind = recommendation.get("kind", "price")
            savings = recommendation.get("monthly_savings_usd")
            if kind == "configuration" or savings is None:
                configuration += kind == "configuration"
                continue
            best[kind] = max(best.get(kind, 0.0), savings)
        for kind, savings in best.items():
            totals[kind] = totals.get(kind, 0.0) + savings
    return {
        "count": count,
        "price_monthly_savings_usd": round(totals["price"], 2),
        "conditional_monthly_savings_usd": round(totals["conditional"], 2),
        "configuration_count": configuration,
        "note": "Savings are not additive across alternatives for the same resource; each is an upper bound "
                "for that resource. Conditional savings depend on the stated condition.",
    }

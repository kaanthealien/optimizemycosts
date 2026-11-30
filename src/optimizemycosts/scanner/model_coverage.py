"""Conservative resource-model inventory from a local AWS provider schema."""

from pathlib import Path
from typing import Any

from optimizemycosts.pricing.declarative import load_resource_specs_dir
from optimizemycosts.pricing.usage import usage_rule_resources
from optimizemycosts.scanner.offer_inventory import provider_resource_types
from optimizemycosts.scanner.terraform import TerraformPlanScanner


_STATIC_PARTIAL = frozenset({
    "aws_instance", "aws_nat_gateway", "aws_db_instance", "aws_redshift_cluster",
    "aws_opensearch_domain", "aws_ebs_volume", "aws_lb",
})
_PLAN_PARTIAL = frozenset({
    "aws_instance", "aws_nat_gateway", "aws_db_instance", "aws_redshift_cluster",
    "aws_opensearch_domain", "aws_ebs_volume", "aws_lb", "aws_eip",
    "aws_elasticache_replication_group", "aws_ecs_service",
})
_STATIC_SCENARIO = frozenset({"aws_eks_cluster"})
_PLAN_USAGE_UNKNOWN = frozenset({"aws_lambda_function", "aws_s3_bucket", "aws_cloudwatch_log_group"})


def resource_model_coverage(schema: Path, specs_dir: Path, provider_version: str | None) -> dict[str, Any]:
    format_version, resources = provider_resource_types(schema)
    specs = load_resource_specs_dir(specs_dir)
    usage = set(usage_rule_resources())
    counts = {
        "verified": 0, "partial_model": 0, "catalog_model_unverified": 0,
        "no_direct_charge_unverified": 0, "unsupported": 0,
    }
    rows = []
    for resource in resources:
        no_direct = resource.startswith("aws_iam_") or resource in TerraformPlanScanner.NO_DIRECT_CHARGE_RESOURCES
        static = (
            "partial" if resource in _STATIC_PARTIAL else
            "scenario" if resource in _STATIC_SCENARIO else
            "usage-scenario" if resource in usage else
            "no-direct-charge" if no_direct else "unknown"
        )
        plan = (
            "partial" if resource in _PLAN_PARTIAL else
            "usage-unknown" if resource in _PLAN_USAGE_UNKNOWN else
            "no-direct-charge" if no_direct else "unknown"
        )
        spec = specs.get(resource)
        if static in {"partial", "scenario"} or plan == "partial":
            status = "partial_model"
        elif resource in usage:
            status = "catalog_model_unverified"
        elif no_direct:
            status = "no_direct_charge_unverified"
        else:
            status = "unsupported"
        counts[status] += 1
        rows.append({
            "resource_type": resource, "status": status,
            "static_estimate": static, "plan_review": plan,
            "built_in_spec": (
                "disabled" if spec and spec.disabled_reason else "opt-in" if spec else "none"
            ),
        })
    return {
        "schema_version": 1, "scope": "provider-resource-model-coverage",
        "provider": "registry.terraform.io/hashicorp/aws",
        "provider_version": provider_version, "terraform_schema_format_version": format_version,
        "counts": counts, "resources": rows,
        "warnings": [
            "No model is marked verified: full lifecycle, independent pricing and configuration evidence has not been established.",
            "Partial models and usage scenarios cover selected charges only; no-direct-charge classifications are not independently verified here.",
            "Built-in specs are opt-in scenarios, not verified resource models. This report does not inspect AWS catalogs.",
        ],
    }

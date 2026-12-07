"""Conservative resource-model inventory from a local AWS provider schema."""

import json
import re
from pathlib import Path
from typing import Any

from optimizemycosts.pricing.declarative import load_resource_specs_dir
from optimizemycosts.pricing.model_validation import REVIEWED_PROVIDER_VERSION, evaluate_model
from optimizemycosts.pricing.no_direct_charge import is_iam_no_direct_charge
from optimizemycosts.pricing.usage import usage_rule_resources
from optimizemycosts.scanner.offer_inventory import provider_resource_types
from optimizemycosts.scanner.terraform import TerraformPlanScanner


_STATIC_PARTIAL = frozenset({
    "aws_instance", "aws_nat_gateway", "aws_db_instance", "aws_redshift_cluster",
    "aws_opensearch_domain", "aws_ebs_volume", "aws_lb", "aws_eip",
    "aws_kms_key", "aws_secretsmanager_secret", "aws_cloudwatch_metric_alarm",
    "aws_cloudwatch_composite_alarm", "aws_cloudwatch_dashboard",
    "aws_route53_zone", "aws_route53_health_check", "aws_route53profiles_profile", "aws_wafv2_web_acl",
    "aws_dynamodb_table", "aws_elasticache_cluster", "aws_mq_broker", "aws_autoscaling_group", "aws_vpc_endpoint",
    "aws_rds_cluster_instance", "aws_vpn_connection", "aws_ec2_transit_gateway_vpc_attachment",
})
_PLAN_PARTIAL = frozenset({
    "aws_instance", "aws_nat_gateway", "aws_db_instance", "aws_redshift_cluster",
    "aws_opensearch_domain", "aws_ebs_volume", "aws_lb", "aws_eip",
    "aws_elasticache_replication_group", "aws_ecs_service",
    "aws_kms_key", "aws_secretsmanager_secret", "aws_cloudwatch_metric_alarm",
    "aws_cloudwatch_composite_alarm", "aws_cloudwatch_dashboard",
    "aws_route53_zone", "aws_route53_health_check", "aws_route53profiles_profile", "aws_wafv2_web_acl",
    "aws_dynamodb_table", "aws_elasticache_cluster", "aws_mq_broker", "aws_vpc_endpoint",
    "aws_rds_cluster_instance", "aws_vpn_connection", "aws_ec2_transit_gateway_vpc_attachment",
})
_STATIC_SCENARIO = frozenset({"aws_eks_cluster"})
_PLAN_USAGE_UNKNOWN = frozenset({
    "aws_lambda_function", "aws_s3_bucket", "aws_cloudwatch_log_group", "aws_flow_log",
})

_PRIORITY_EVIDENCE: dict[str, dict[str, Any]] = {
    "aws_instance": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/ec2/pricing/on-demand/",
        "components": [
            {"name": "on_demand_compute_hours", "coverage": "partial",
             "inputs": ["instance_type", "region"], "unit": "Hrs"},
            {"name": "data_transfer", "coverage": "not_included"},
        ],
    },
    "aws_ebs_volume": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/ebs/pricing/",
        "components": [
            {"name": "volume_storage", "coverage": "partial",
             "inputs": ["type", "size", "iops", "throughput", "region"], "unit": "GB-Mo"},
            {"name": "additional_iops_and_throughput", "coverage": "not_included"},
            {"name": "snapshots", "coverage": "not_included"},
        ],
    },
    "aws_nat_gateway": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/vpc/pricing/",
        "components": [
            {"name": "public_zonal_gateway_hours", "coverage": "partial",
             "inputs": ["connectivity_type", "availability_mode", "region"], "unit": "Hrs"},
            {"name": "regional_gateway_hours", "coverage": "not_included"},
            {"name": "data_processing_and_transfer", "coverage": "not_included"},
        ],
    },
    "aws_ecs_service": {
        "classification": "indirect_charge_possible",
        "pricing_url": "https://aws.amazon.com/fargate/pricing/",
        "components": [
            {"name": "fargate_vcpu_and_memory", "coverage": "plan_partial",
             "inputs": ["desired_count", "launch_type", "task_definition",
                        "task_definition.cpu", "task_definition.memory",
                        "task_definition.runtime_platform", "region"],
             "unit": "vCPU-Hours and GB-Hours"},
            {"name": "additional_ephemeral_storage", "coverage": "not_included"},
        ],
    },
    "aws_ecs_task_definition": {
        "classification": "indirect_charge_possible",
        "pricing_url": "https://aws.amazon.com/ecs/pricing/",
        "components": [
            {"name": "underlying_task_resources", "coverage": "plan_partial_via_service"},
        ],
    },
    "aws_elasticache_replication_group": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/elasticache/pricing/",
        "components": [
            {"name": "provisioned_node_hours", "coverage": "plan_partial",
             "inputs": ["node_type", "engine", "number_cache_clusters or num_cache_clusters", "region"],
             "unit": "Hrs"},
            {"name": "backup_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_eip": {
        "classification": "conditional_charge_possible",
        "pricing_url": "https://aws.amazon.com/vpc/pricing/",
        "components": [
            {"name": "amazon_public_ipv4_hours", "coverage": "plan_partial",
             "inputs": ["public_ipv4_pool", "customer_owned_ipv4_pool", "region"], "unit": "Hrs"},
            {"name": "non_amazon_address_pools", "coverage": "not_comprehensively_modeled"},
        ],
    },
    "aws_vpn_connection": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/vpn/pricing/",
        "checked_at": "2026-12-03",
        "components": [
            {"name": "standard_ipsec_connection_hours", "coverage": "partial",
             "inputs": ["type", "region"], "unit": "Hrs"},
            {"name": "transfer_acceleration_and_tunnel_ipv4", "coverage": "not_included"},
            {"name": "transit_gateway_attachment", "coverage": "not_included"},
        ],
    },
    "aws_ec2_transit_gateway_vpc_attachment": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/transit-gateway/pricing/",
        "checked_at": "2026-12-03",
        "components": [
            {"name": "vpc_attachment_hours", "coverage": "partial", "inputs": ["region"], "unit": "hour"},
            {"name": "data_processing_and_transfer", "coverage": "not_included"},
        ],
    },
    "aws_cloudwatch_log_group": {
        "classification": "usage_charge_possible",
        "pricing_url": "https://aws.amazon.com/cloudwatch/pricing/",
        "components": [
            {"name": "log_ingestion_and_storage", "coverage": "static_usage_scenario",
             "inputs": ["standard_custom_ingested_gb", "stored_gb_month", "region"],
             "unit": "GB and GB-Mo"},
        ],
    },
    "aws_vpc": {
        "classification": "no_direct_charge",
        "pricing_url": "https://aws.amazon.com/vpc/faqs/",
        "components": [
            {"name": "vpc_itself", "coverage": "no_direct_charge"},
            {"name": "associated_services_and_data_transfer", "coverage": "not_included"},
        ],
    },
}

_REVIEWED_EVIDENCE: dict[str, dict[str, Any]] = {
    "aws_iam_role": {
        "classification": "no_direct_charge",
        "pricing_url": "https://aws.amazon.com/iam/faqs/",
        "reason": "IAM is offered at no additional charge; services accessed using the role may incur charges.",
        "components": [{"name": "iam_role", "coverage": "no_direct_charge"}],
    },
    "aws_iam_role_policy": {
        "classification": "no_direct_charge",
        "pricing_url": "https://aws.amazon.com/iam/faqs/",
        "reason": "An inline IAM role policy has no additional IAM charge; related service charges are separate.",
        "components": [{"name": "iam_inline_policy", "coverage": "no_direct_charge"}],
    },
    "aws_iam_role_policy_attachment": {
        "classification": "no_direct_charge",
        "pricing_url": "https://aws.amazon.com/iam/faqs/",
        "reason": "Attaching an IAM policy to a role has no additional IAM charge; related service charges are separate.",
        "components": [{"name": "iam_policy_attachment", "coverage": "no_direct_charge"}],
    },
    "aws_flow_log": {
        "classification": "usage_charge_possible",
        "pricing_url": "https://docs.aws.amazon.com/vpc/latest/userguide/flow-logs.html#flow-logs-pricing",
        "reason": "Publishing VPC flow logs incurs vended-log ingestion and archival charges; destination charges may also apply.",
        "components": [{"name": "vended_log_ingestion_and_archival", "coverage": "not_included"}],
    },
    "aws_ecs_cluster": {
        "classification": "indirect_charge_possible",
        "pricing_url": "https://aws.amazon.com/ecs/pricing/",
        "reason": "ECS orchestration has no additional charge; compute, managed-instance fees and other services may be charged.",
        "components": [{"name": "underlying_compute_and_services", "coverage": "not_included"}],
    },
    "aws_db_instance": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/rds/pricing/",
        "reason": "RDS DB instance compute is metered; storage, backups, licensing and other charges may also apply.",
        "components": [
            {"name": "db_instance_compute", "coverage": "partial"},
            {"name": "storage_backup_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_eks_cluster": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/eks/pricing/",
        "reason": "EKS charges per cluster hour, with support-tier and optional feature charges; workers are separate.",
        "components": [
            {"name": "standard_support_cluster_hours", "coverage": "static_usage_scenario"},
            {"name": "extended_support_workers_and_features", "coverage": "not_included"},
        ],
    },
    "aws_s3_bucket": {
        "classification": "usage_charge_possible",
        "pricing_url": "https://aws.amazon.com/s3/pricing/",
        "reason": "Objects, requests, transfers and optional bucket features can incur S3 charges.",
        "components": [
            {"name": "standard_storage", "coverage": "static_usage_scenario"},
            {"name": "requests_other_storage_classes_and_features", "coverage": "not_included"},
        ],
    },
    "aws_lambda_function": {
        "classification": "usage_charge_possible",
        "pricing_url": "https://aws.amazon.com/lambda/pricing/",
        "reason": "Lambda charges depend on requests, duration and configuration; other compute modes and features differ.",
        "components": [
            {"name": "on_demand_requests_and_duration", "coverage": "static_usage_scenario"},
            {"name": "other_compute_modes_and_features", "coverage": "not_included"},
        ],
    },
    "aws_lb": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/elasticloadbalancing/pricing/",
        "reason": "Load balancers incur hourly and usage charges, varying by type; IP and data transfer can be additional.",
        "components": [
            {"name": "application_and_network_lb_hours", "coverage": "partial"},
            {"name": "capacity_units_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_dynamodb_table": {
        "classification": "conditional_charge_possible",
        "pricing_url": "https://aws.amazon.com/dynamodb/pricing/",
        "reason": "DynamoDB charges for storage and reads and writes, with on-demand or provisioned capacity and free-tier conditions.",
        "components": [
            {"name": "on_demand_requests_and_standard_storage", "coverage": "static_usage_scenario"},
            {"name": "provisioned_capacity_and_other_features", "coverage": "not_included"},
        ],
    },
    "aws_opensearch_domain": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/opensearch-service/pricing/",
        "reason": "Managed OpenSearch domains incur instance, storage and transfer charges.",
        "components": [
            {"name": "data_node_hours", "coverage": "partial"},
            {"name": "storage_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_redshift_cluster": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/redshift/pricing/",
        "reason": "Provisioned Redshift clusters incur node-hour charges and can incur separate storage and usage charges.",
        "components": [
            {"name": "provisioned_node_hours", "coverage": "partial"},
            {"name": "storage_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_elasticache_cluster": {
        "classification": "direct_charge_possible",
        "pricing_url": "https://aws.amazon.com/elasticache/pricing/",
        "reason": "Provisioned ElastiCache nodes are billed by time; other charges may also apply.",
        "components": [{"name": "provisioned_node_hours", "coverage": "not_included"}],
    },
    "aws_route53_zone": {
        "classification": "conditional_charge_possible",
        "pricing_url": "https://aws.amazon.com/route53/pricing/",
        "reason": "Hosted zones are charged monthly with an exception for testing; queries and optional features may also be charged.",
        "components": [{"name": "hosted_zone_and_queries", "coverage": "not_included"}],
    },
    "aws_sqs_queue": {
        "classification": "usage_charge_possible",
        "pricing_url": "https://aws.amazon.com/sqs/pricing/",
        "reason": "SQS requests are metered by request type and payload; shared free tier and additional service charges can apply.",
        "components": [
            {"name": "standard_and_fifo_requests", "coverage": "static_usage_scenario"},
            {"name": "fair_queue_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_sns_topic": {
        "classification": "usage_charge_possible",
        "pricing_url": "https://aws.amazon.com/sns/pricing/",
        "reason": "SNS topic charges depend on requests, deliveries and topic type.",
        "components": [
            {"name": "standard_and_fifo_requests", "coverage": "static_usage_scenario"},
            {"name": "deliveries_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_athena_workgroup": {
        "classification": "usage_charge_possible",
        "pricing_url": "https://aws.amazon.com/athena/pricing/",
        "reason": "Workgroup queries and Spark executions are metered; capacity reservations and related services can add charges.",
        "components": [
            {"name": "on_demand_sql_and_spark", "coverage": "static_usage_scenario"},
            {"name": "reserved_capacity_and_related_services", "coverage": "not_included"},
        ],
    },
    "aws_ecr_repository": {
        "classification": "usage_charge_possible",
        "pricing_url": "https://aws.amazon.com/ecr/pricing/",
        "reason": "ECR repositories incur storage and transfer charges subject to applicable free tiers.",
        "components": [
            {"name": "active_storage", "coverage": "static_usage_scenario"},
            {"name": "transfer_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_apigatewayv2_api": {
        "classification": "usage_charge_possible",
        "pricing_url": "https://aws.amazon.com/api-gateway/pricing/",
        "reason": "HTTP and WebSocket API usage is metered differently; data transfer and other charges can apply.",
        "components": [
            {"name": "http_requests", "coverage": "static_usage_scenario"},
            {"name": "websocket_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_kinesis_stream": {
        "classification": "conditional_charge_possible",
        "pricing_url": "https://aws.amazon.com/kinesis/data-streams/pricing/",
        "reason": "Kinesis stream charges depend on capacity mode, data, duration and optional features.",
        "components": [
            {"name": "provisioned_shard_hours_and_put_units", "coverage": "static_usage_scenario"},
            {"name": "on_demand_and_other_charges", "coverage": "not_included"},
        ],
    },
    "aws_secretsmanager_secret": {
        "classification": "conditional_charge_possible",
        "pricing_url": "https://aws.amazon.com/secrets-manager/pricing/",
        "reason": "Secrets Manager bills stored secrets and API calls, subject to applicable free trials and credits.",
        "components": [
            {"name": "secret_months_and_api_calls", "coverage": "static_usage_scenario"},
            {"name": "related_service_charges", "coverage": "not_included"},
        ],
    },
    "aws_kms_key": {
        "classification": "conditional_charge_possible",
        "pricing_url": "https://aws.amazon.com/kms/pricing/",
        "reason": "Customer-managed keys and rotations may incur storage charges; request pricing and exceptions vary.",
        "components": [
            {"name": "key_version_months_and_standard_requests", "coverage": "static_usage_scenario"},
            {"name": "other_requests_and_related_services", "coverage": "not_included"},
        ],
    },
}


def provider_version_from_lock_file(path: Path) -> str:
    """Read the AWS provider version from a .terraform.lock.hcl file."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Could not read lock file: {exc}") from exc
    match = re.search(
        r'provider\s+"registry\.terraform\.io/hashicorp/aws"\s*\{[^}]*?version\s*=\s*"([^"]+)"', text, re.S
    )
    if match is None:
        raise ValueError("The lock file does not pin registry.terraform.io/hashicorp/aws.")
    return match.group(1)


def _resource_attributes(schema: Path, names: set[str]) -> dict[str, set[str]]:
    document = json.loads(schema.read_text(encoding="utf-8"))
    resource_schemas = document["provider_schemas"]["registry.terraform.io/hashicorp/aws"]["resource_schemas"]
    result: dict[str, set[str]] = {}
    for name in names:
        block = resource_schemas.get(name, {}).get("block", {})
        result[name] = set(block.get("attributes", {})) | set(block.get("block_types", {}))
    return result


def resource_model_coverage(
    schema: Path, specs_dir: Path, provider_version: str | None,
    *, provider_version_source: str | None = None, pricing: Any | None = None,
) -> dict[str, Any]:
    format_version, resources = provider_resource_types(schema)
    from optimizemycosts.pricing.model_validation import MODELS

    linked_types = {review.resource_type for spec in MODELS.values() for review in spec.linked}
    attributes_by_resource = _resource_attributes(schema, (set(MODELS) | linked_types) & set(resources))
    validations = {
        name: evaluate_model(
            name, attributes_by_resource.get(name), provider_version, pricing,
            {review.resource_type: attributes_by_resource[review.resource_type]
             for review in MODELS[name].linked if review.resource_type in attributes_by_resource},
        )
        for name in MODELS if name in resources
    }
    specs = load_resource_specs_dir(specs_dir)
    usage = set(usage_rule_resources())
    counts = {
        "verified": 0, "partial_model": 0, "catalog_model_unverified": 0,
        "no_direct_charge_unverified": 0, "unsupported": 0,
    }
    classification_counts: dict[str, int] = {}
    rows = []
    for resource in resources:
        no_direct = is_iam_no_direct_charge(resource) or resource in TerraformPlanScanner.NO_DIRECT_CHARGE_RESOURCES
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
        validation = validations.get(resource)
        if validation is not None and validation["verified"]:
            status = "verified"
        elif static in {"partial", "scenario"} or plan == "partial":
            status = "partial_model"
        elif resource in usage:
            status = "catalog_model_unverified"
        elif no_direct:
            status = "no_direct_charge_unverified"
        else:
            status = "unsupported"
        counts[status] += 1
        evidence = _PRIORITY_EVIDENCE.get(resource) or _REVIEWED_EVIDENCE.get(resource)
        classification = evidence["classification"] if evidence else "unknown"
        classification_counts[classification] = classification_counts.get(classification, 0) + 1
        rows.append({
            "resource_type": resource, "status": status,
            "static_estimate": static, "plan_review": plan,
            "built_in_spec": (
                "disabled" if spec and spec.disabled_reason else "opt-in" if spec else "none"
            ),
            "priority": (
                "sample_vertical_slice"
                if resource in _PRIORITY_EVIDENCE and resource != "aws_vpc"
                or resource in {"aws_iam_role", "aws_iam_role_policy", "aws_iam_role_policy_attachment",
                                "aws_flow_log", "aws_ecs_cluster"} else "unassessed"
            ),
            "cost_classification": classification,
            "classification_evidence": [{
                "source": evidence["pricing_url"],
                "checked_at": evidence.get(
                    "checked_at", "2026-12-01" if resource in _REVIEWED_EVIDENCE else "2026-11-30",
                ),
                "scope": "AWS service pricing only; complete configuration and lifecycle remain unverified",
            }, *([{
                "source": f"https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.73.0/website/docs/r/{resource[4:]}.html.markdown",
                "checked_at": "2026-12-01",
                "scope": "Terraform provider 6.73.0 resource description, not price-model validation",
            }] if resource in _REVIEWED_EVIDENCE else [])] if evidence else [],
            "classification_reason": (
                evidence["reason"] if resource in _REVIEWED_EVIDENCE and evidence else
                "The VPC itself has no additional charge; related services and data transfer can be charged."
                if resource == "aws_vpc" else
                "Service pricing evidence describes possible charges, not all resource configurations."
                if evidence else
                "Independent resource-level cost classification has not been established."
            ),
            "price_components": evidence["components"] if evidence else [],
            "model_evidence": (
                "verified" if validation is not None and validation["verified"]
                else "service_pricing_reviewed" if evidence else "unassessed"
            ),
            **({"validation": validation} if validation is not None else {}),
        })
    return {
        "schema_version": 1, "scope": "provider-resource-model-coverage",
        "provider": "registry.terraform.io/hashicorp/aws",
        "provider_version": provider_version,
        "provider_version_source": provider_version_source or (
            "caller-supplied (unverified)" if provider_version else "not provided"
        ),
        "reviewed_provider_version": REVIEWED_PROVIDER_VERSION,
        "terraform_schema_format_version": format_version,
        "counts": counts, "cost_classification_counts": dict(sorted(classification_counts.items())),
        "resources": rows,
        "warnings": [
            "A model is verified only when every validation gate passes; verified is not a complete bill: "
            "usage-based and external components stay listed as excluded and are never zero.",
            "Partial models and usage scenarios cover selected charges only; legacy no-direct-charge statuses are not independently verified.",
            "Built-in specs are opt-in scenarios, not verified resource models. This report does not inspect AWS catalogs.",
            "Cost classifications are limited to independently cited service pricing; other resource classifications remain unknown.",
        ],
    }

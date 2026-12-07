"""Documented provider defaults, applied only when the configuration omits the argument.

Terraform reports an unset optional+computed argument as unknown in a plan, and a static scan sees
no value at all, so both would otherwise leave the price unknown for the most common resources.
A default is applied only when the argument is provably absent from the configuration; an argument
that is configured as an unresolved expression keeps its unknown value.

Every rule names the source of the default. The plan scanner and the static estimator call the same
function, so the two paths cannot disagree.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

TF_DOCS = "https://registry.terraform.io/providers/hashicorp/aws/6.74.0/docs/resources/"
RDS_API = "https://docs.aws.amazon.com/AmazonRDS/latest/APIReference/API_CreateDBInstance.html"
LOGS_API = "https://docs.aws.amazon.com/AmazonCloudWatchLogs/latest/APIReference/API_CreateLogGroup.html"


@dataclass(frozen=True)
class Default:
    resource_type: str
    argument: str
    value: Any
    source: str
    # The default is unsafe if any of these arguments is configured (they change what is created).
    unless_configured: tuple[str, ...] = ()
    when: Callable[[dict[str, Any]], bool] | None = None


DEFAULTS: tuple[Default, ...] = (
    Default("aws_db_instance", "multi_az", False, RDS_API + " (MultiAZ is off unless requested)"),
    Default("aws_elasticache_replication_group", "engine", "redis", TF_DOCS + "elasticache_replication_group (engine: default redis)"),
    Default(
        "aws_elasticache_replication_group", "num_cache_clusters", 1,
        TF_DOCS + "elasticache_replication_group (num_cache_clusters: defaults to 1)",
        unless_configured=(
            "num_node_groups", "replicas_per_node_group", "node_group_configuration",
            "global_replication_group_id", "cluster_mode",
        ),
    ),
    Default("aws_redshift_cluster", "multi_az", False, TF_DOCS + "redshift_cluster (multi_az is optional and off)"),
    Default(
        "aws_redshift_cluster", "number_of_nodes", 1, TF_DOCS + "redshift_cluster (number_of_nodes: default is 1)",
        when=lambda values: values.get("cluster_type") != "multi-node",
    ),
    Default(
        "aws_nat_gateway", "availability_mode", "zonal", TF_DOCS + "nat_gateway (availability_mode: defaults to zonal)",
        unless_configured=("vpc_id", "availability_zone_address"),
    ),
    Default("aws_nat_gateway", "connectivity_type", "public", TF_DOCS + "nat_gateway (connectivity_type: defaults to public)"),
    Default("aws_ebs_volume", "type", "gp2", TF_DOCS + "ebs_volume (type: Default gp2)"),
    Default(
        "aws_ebs_volume", "iops", 3000, "https://aws.amazon.com/ebs/pricing/ (gp3 includes a 3,000 IOPS baseline)",
        when=lambda values: values.get("type") == "gp3",
    ),
    Default(
        "aws_ebs_volume", "throughput", 125, "https://aws.amazon.com/ebs/pricing/ (gp3 includes a 125 MB/s baseline)",
        when=lambda values: values.get("type") == "gp3",
    ),
    Default(
        "aws_rds_cluster", "storage_type", "", TF_DOCS + "rds_cluster (storage_type: Default \"\" for Aurora DB Clusters)",
        when=lambda values: values.get("engine") in ("aurora-mysql", "aurora-postgresql"),
    ),
    Default("aws_vpc_endpoint", "vpc_endpoint_type", "Gateway", TF_DOCS + "vpc_endpoint (vpc_endpoint_type: Defaults to Gateway)"),
    Default("aws_lb", "load_balancer_type", "application", TF_DOCS + "lb (load_balancer_type: default application)"),
    Default(
        "aws_eip", "public_ipv4_pool", "amazon", TF_DOCS + "eip (public_ipv4_pool: EC2 pool identifier or amazon)",
        unless_configured=("customer_owned_ipv4_pool", "ipam_pool_id", "address"),
    ),
    Default("aws_sqs_queue", "fifo_queue", False, TF_DOCS + "sqs_queue (fifo_queue: defaults to false)"),
    Default("aws_sns_topic", "fifo_topic", False, TF_DOCS + "sns_topic (fifo_topic: Default is false)"),
    Default(
        "aws_cloudwatch_log_group", "log_group_class", "STANDARD",
        LOGS_API + " (logGroupClass defaults to STANDARD when omitted)",
    ),
    Default("aws_lambda_function", "architectures", ["x86_64"], TF_DOCS + 'lambda_function (architectures: Default is ["x86_64"])'),
    Default("aws_lambda_function", "memory_size", 128, TF_DOCS + "lambda_function (memory_size: Defaults to 128)"),
    Default("aws_dynamodb_table", "billing_mode", "PROVISIONED", TF_DOCS + "dynamodb_table (billing_mode: Defaults to PROVISIONED)"),
    Default("aws_dynamodb_table", "table_class", "STANDARD", TF_DOCS + "dynamodb_table (table_class: Default STANDARD)"),
    Default("aws_flow_log", "log_destination_type", "cloud-watch-logs", TF_DOCS + "flow_log (log_destination_type: Default cloud-watch-logs)"),
    Default("aws_mq_broker", "deployment_mode", "SINGLE_INSTANCE", TF_DOCS + "mq_broker (deployment_mode: Default SINGLE_INSTANCE)"),
)

_BY_TYPE: dict[str, tuple[Default, ...]] = {}
for _rule in DEFAULTS:
    _BY_TYPE[_rule.resource_type] = _BY_TYPE.get(_rule.resource_type, ()) + (_rule,)


def default_arguments(resource_type: str) -> tuple[str, ...]:
    return tuple(rule.argument for rule in _BY_TYPE.get(resource_type, ()))


def apply_defaults(
    resource_type: str, values: dict[str, Any], configured: set[str] | frozenset[str] | None,
) -> dict[str, Any]:
    """Return ``values`` with the documented defaults for arguments the configuration omits.

    ``configured`` is the set of argument names present in the configuration. When it is None the
    configuration is unavailable, so omission cannot be proven and nothing is defaulted. A value that
    is already known (for example from state in an update plan) is never overridden.
    """
    rules = _BY_TYPE.get(resource_type)
    if not rules or configured is None:
        return values
    result = dict(values)
    for rule in rules:
        if rule.argument in configured or any(name in configured for name in rule.unless_configured):
            continue
        if result.get(rule.argument) is not None:
            continue
        if rule.when is not None and not rule.when(result):
            continue
        result[rule.argument] = rule.value
    return result

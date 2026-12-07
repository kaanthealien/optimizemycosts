"""One table of the arguments that make a modeled price unknown, shared by plan and static paths.

A guard is an allow-list: the argument may be absent or hold one of the listed safe values. Any
other value, including a value that is unknown at plan time or an unresolved expression in static
code, means the configuration is outside the reviewed model and the price stays unknown.

The model validation registry derives its guard attributes from this table, so a guard cannot be
added or removed without the evidence review noticing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

# Placeholder for an argument whose value is unknown or unresolved while the argument is configured.
UNKNOWN = "__unknown__"

# A Local Zone or Wavelength Zone name is a region code followed by an extra suffix after the
# region number ("us-west-2-lax-1a", "us-east-1-wl1-bos-wlz-1"). A standard zone ("us-east-1a") has
# a letter directly after the number.
_SPECIAL_ZONE = re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d-[a-z0-9-]+")


def unset(value: Any) -> bool:
    """True for an argument that is absent: None, an empty string or an empty list.

    A block that is present but empty (``[{}]`` in parsed HCL, ``{"__block__": True}`` from the static
    helper) is *set*: for example ``instance_market_options {}`` already selects spot."""
    return value is None or value == "" or value == []


def standard_zone(value: Any) -> bool:
    """False only for a literal Local Zone or Wavelength Zone, which use a different price list.

    A zone that is unset or cannot be resolved (a reference, a variable) is not rejected: it is
    computed from the subnet in almost every real configuration. This is a documented limitation:
    special zones are detected only when the zone is a literal."""
    return not (isinstance(value, str) and _SPECIAL_ZONE.fullmatch(value))


@dataclass(frozen=True)
class Guard:
    attribute: str
    safe: Callable[[Any], bool]
    reason: str


def _unset_guard(attribute: str, reason: str) -> Guard:
    return Guard(attribute, unset, reason)


GUARDS: dict[str, tuple[Guard, ...]] = {
    "aws_secretsmanager_secret": (
        _unset_guard("replica", "Replica secrets are not modeled."),
        _unset_guard("type", "Managed external secrets are not modeled."),
    ),
    "aws_cloudwatch_metric_alarm": (
        _unset_guard("metric_query", "Metric math and query alarms are billed per metric in the expression."),
        _unset_guard("threshold_metric_id", "Anomaly detection alarms add two band metrics."),
        _unset_guard("evaluation_criteria", "PromQL alarms add query charges."),
        _unset_guard("evaluation_interval", "PromQL alarms add query charges."),
        _unset_guard("warm_up_configuration", "Alarm warm-up configuration is not reviewed."),
    ),
    "aws_vpc_endpoint": (
        _unset_guard("resource_configuration_arn", "Resource endpoints are priced per resource."),
        _unset_guard("service_network_arn", "Service network endpoints are priced differently."),
    ),
    "aws_ebs_volume": (
        _unset_guard("outpost_arn", "Outposts storage is priced differently."),
        _unset_guard("volume_initialization_rate", "Provisioned initialization rate is an extra charge."),
        Guard("availability_zone", standard_zone, "Local and Wavelength Zone volumes use a different price list."),
    ),
    "aws_eip": (
        _unset_guard("address", "BYOIP addresses are not modeled."),
        _unset_guard("ipam_pool_id", "IPAM pool allocations are not modeled."),
        _unset_guard("network_border_group", "Border-group placement can use a different price list."),
        Guard("domain", lambda v: unset(v) or v == "vpc", "Only VPC addresses are modeled."),
    ),
    "aws_vpn_connection": (
        _unset_guard("vpn_concentrator_id", "VPN concentrator connections have a different hourly rate."),
        _unset_guard("tunnel_bandwidth", "High-bandwidth VPN connections have a different hourly rate."),
    ),
    "aws_lb": (
        _unset_guard("customer_owned_ipv4_pool", "Customer-owned address pools are not modeled."),
        _unset_guard("minimum_load_balancer_capacity", "Reserved capacity is billed per capacity unit."),
        _unset_guard("ipam_pools", "IPAM pool addresses are not modeled."),
    ),
    "aws_instance": (
        Guard("tenancy", lambda v: unset(v) or v == "default", "Only shared tenancy is modeled."),
        _unset_guard("instance_market_options", "Spot and other market options are not modeled."),
        _unset_guard("host_id", "Dedicated Hosts are not modeled."),
        _unset_guard("host_resource_group_arn", "Dedicated Hosts are not modeled."),
        _unset_guard("outpost_arn", "Outposts instances are not modeled."),
        _unset_guard("launch_template", "A launch template can set tenancy, market options and the OS."),
        Guard("get_password_data", lambda v: unset(v) or v is False, "Password data is read for Windows instances."),
        Guard("availability_zone", standard_zone, "Local and Wavelength Zone instances use a different price list."),
        _unset_guard("capacity_reservation_specification", "A targeted reservation is billed on the reservation."),
    ),
    "aws_db_instance": (
        Guard("backup_target", lambda v: unset(v) or v == "region", "RDS on Outposts is not modeled."),
        Guard("customer_owned_ip_enabled", lambda v: unset(v) or v is False, "RDS on Outposts is not modeled."),
        Guard("availability_zone", standard_zone, "Local Zone instances use a different price list."),
    ),
    "aws_elasticache_replication_group": (
        _unset_guard("node_group_configuration", "Per-shard replica counts are not modeled."),
        Guard("durability", lambda v: unset(v) or v == "default", "Durability modes are separate products."),
        # Data tiering is a boolean; r6gd nodes have their own price rows. An unresolved value is unsafe.
        Guard("data_tiering_enabled", lambda v: unset(v) or isinstance(v, bool), "Data tiering must be literal."),
        _unset_guard("global_replication_group_id", "Secondary global groups take their node type elsewhere."),
    ),
    "aws_redshift_cluster": (
        _unset_guard("snapshot_identifier", "Restored clusters are not modeled."),
        _unset_guard("snapshot_arn", "Restored clusters are not modeled."),
        _unset_guard("snapshot_cluster_identifier", "Restored clusters are not modeled."),
    ),
    "aws_opensearch_domain": (),
    # The cluster selects the tier of its instances' price; these variants have other products.
    "aws_rds_cluster": (
        Guard("engine_mode", lambda v: unset(v) or v == "provisioned",
              "Serverless v1, parallel query and global engine modes are not modeled."),
        _unset_guard("scaling_configuration", "Aurora Serverless v1 is billed per ACU-hour."),
        Guard("cluster_scalability_type", lambda v: unset(v) or v == "standard",
              "Aurora Limitless Database is billed per ACU-hour."),
        _unset_guard("db_cluster_instance_class", "Multi-AZ DB clusters are not Aurora and are not modeled."),
    ),
    "aws_dynamodb_table": (
        _unset_guard("replica", "Global table replicas add replicated write capacity and cross-Region charges."),
        _unset_guard("global_secondary_index", "Global secondary indexes provision their own read and write capacity."),
    ),
    "aws_elasticache_cluster": (
        _unset_guard("replication_group_id", "Clusters belonging to a replication group are billed on the replication group."),
        _unset_guard("preferred_outpost_arn", "Outposts clusters use a different price list."),
        _unset_guard("outpost_mode", "Outposts clusters use a different price list."),
        Guard("availability_zone", standard_zone, "Local Zone clusters use a different price list."),
    ),
    "aws_mq_broker": (
        Guard("data_replication_mode", lambda v: unset(v) or v == "NONE", "Cross-region data replication (CRDR) brokers use a separate price list."),
    ),
    "aws_autoscaling_group": (
        _unset_guard("mixed_instances_policy", "Mixed instance policies combine instance types and purchase options."),
        _unset_guard("launch_configuration", "Launch configurations are not modeled; use launch_template."),
    ),
}


def guard_attributes(resource_type: str) -> tuple[str, ...]:
    return tuple(guard.attribute for guard in GUARDS.get(resource_type, ()))


def guard_violation(resource_type: str, values: dict[str, Any]) -> str | None:
    """Return the reason the configuration is outside the reviewed model, or None."""
    for guard in GUARDS.get(resource_type, ()):
        if guard.attribute not in values:
            continue
        value = values[guard.attribute]
        if value == UNKNOWN or not guard.safe(value):
            return f"{guard.attribute}: {guard.reason}"
    return None

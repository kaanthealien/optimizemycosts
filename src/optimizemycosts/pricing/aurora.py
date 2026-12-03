"""Aurora provisioned instance hours.

The instance-hour rate of an Aurora DB instance depends on the storage configuration of its cluster:
Aurora Standard and Aurora I/O-Optimized are separate price list products. The instance resource
(``aws_rds_cluster_instance``) does not carry that choice, so the tier is read from the cluster
resource the instance points to. When the cluster cannot be found, is outside the reviewed model or
its storage type is unknown, the price stays unknown; Standard is never assumed.
"""

from __future__ import annotations

import re
from typing import Any

from optimizemycosts.pricing.aws import AURORA_ENGINE_NAMES
from optimizemycosts.pricing.price_guards import UNKNOWN, guard_violation

INSTANCE_CLASS = re.compile(r"db\.[a-z0-9]+\.[a-z0-9]+")
# aurora is the API value of a Standard cluster, which Terraform reports for clusters in state;
# an empty or omitted storage_type also selects Standard. aurora-iopt1 selects I/O-Optimized.
STANDARD_STORAGE_TYPES = frozenset({"", "aurora"})
IO_OPTIMIZED_STORAGE_TYPES = frozenset({"aurora-iopt1"})
STANDARD = "standard"
IO_OPTIMIZED = "io-optimized"

# Reference to the cluster in the instance's cluster_identifier: aws_rds_cluster.NAME[.id|.cluster_identifier]
CLUSTER_REFERENCE = re.compile(
    r"(?:\$\{)?aws_rds_cluster\.(?P<name>[A-Za-z0-9_-]+)(?P<index>\[\d+\])?"
    r"(?:\.(?:id|cluster_identifier))?\}?"
)


def cluster_storage_tier(cluster: dict[str, Any]) -> tuple[str | None, str | None]:
    """(tier, None) for a cluster inside the reviewed model, else (None, the reason it is not)."""
    engine = cluster.get("engine")
    if engine == UNKNOWN or not isinstance(engine, str) or engine not in AURORA_ENGINE_NAMES:
        return None, "Only Aurora MySQL and Aurora PostgreSQL clusters (aurora-mysql, aurora-postgresql) are priced."
    violation = guard_violation("aws_rds_cluster", cluster)
    if violation is not None:
        return None, f"The cluster is outside the reviewed model: {violation}"
    storage = cluster.get("storage_type")
    if storage is None or storage == UNKNOWN:
        return None, "The cluster storage type is unknown, so Standard and I/O-Optimized rates cannot be told apart."
    if storage in STANDARD_STORAGE_TYPES:
        return STANDARD, None
    if storage in IO_OPTIMIZED_STORAGE_TYPES:
        return IO_OPTIMIZED, None
    return None, "The cluster storage type is not Aurora Standard or Aurora I/O-Optimized."


def aurora_instance_price(pricing: Any, values: dict[str, Any], region: str):
    """Instance hours x 730; ``values['storage_tier']`` comes from the cluster (see ``cluster_storage_tier``)."""
    instance_class = values.get("instance_class")
    engine = values.get("engine")
    tier = values.get("storage_tier")
    quote_method = getattr(pricing, "aurora_instance_hourly_quote", None)
    if (
        not isinstance(instance_class, str) or not INSTANCE_CLASS.fullmatch(instance_class)
        or engine not in AURORA_ENGINE_NAMES or tier not in (STANDARD, IO_OPTIMIZED)
        or not callable(quote_method)
    ):
        # db.serverless instances are billed per ACU-hour and are not modeled.
        return None, None, None
    quote = quote_method(instance_class, region, engine=engine, io_optimized=tier == IO_OPTIMIZED)
    if quote is None or quote.currency != "USD" or quote.unit != "Hrs":
        return None, None, None
    return round(quote.amount * 730, 2), quote, 730

"""AWS Pricing API client (dynamic, on-demand).

Uses the public AWS Price List API (``pricing`` service, us-east-1), or a
credential-free compact public catalog with a bundled snapshot fallback.
Unsupported regions and products remain unpriced rather than using estimates.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from math import isfinite
from pathlib import Path
from typing import Optional

import httpx

from optimizemycosts.config import DEFAULT_REGION
from optimizemycosts.pricing.catalog_builder import FIXED_FEE_PRODUCTS

RDS_ENGINE_NAMES = {
    "mysql": "MySQL",
    "postgres": "PostgreSQL",
    "mariadb": "MariaDB",
}
AURORA_ENGINE_NAMES = {
    "aurora-mysql": "Aurora MySQL",
    "aurora-postgresql": "Aurora PostgreSQL",
}
AURORA_KINDS = frozenset({"aurora_instance", "aurora_instance_io_optimized"})
ELASTICACHE_ENGINE_NAMES = {
    "redis": "Redis",
    "memcached": "Memcached",
    "valkey": "Valkey",
}

PUBLIC_CATALOG_URL = (
    "https://raw.githubusercontent.com/kaanthealien/optimizemycosts/main/"
    "src/optimizemycosts/data/aws-price-catalog.json.gz"
)
PUBLIC_CATALOG_CACHE_TTL = timedelta(hours=24)
PUBLIC_CATALOG_MAX_BYTES = 30 * 1024 * 1024
PUBLIC_CATALOG_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024


# Pseudo filter selecting a catalog kind directly; it is not a product attribute.
_KIND_FIELD = "__kind"
_ZONAL_NAT_HOURS = re.compile(r"(?:[A-Z0-9]+-)?NatGateway-Hours")


def _ipv4_usage_kind(usage_type: str) -> str:
    if usage_type.endswith("PublicIPv4:InUseAddress"):
        return "in-use"
    if usage_type.endswith("PublicIPv4:IdleAddress"):
        return "idle"
    return "other"


@dataclass(frozen=True)
class CatalogPrice:
    """A price-list dimension with its catalog provenance."""

    amount: float
    currency: str
    unit: str
    effective_date: Optional[str]
    description: str
    sku: str
    source: str = "AWS Price List Query API"
    catalog_publication_date: Optional[str] = None


class AWSPricing:
    """Base for offline price sources; quotes come from the bundled or regional catalogs, never a live API."""

    def __init__(self, region: str = DEFAULT_REGION) -> None:
        self.region = region
        self.pricing_checked_at: Optional[datetime] = None
        self.catalog_published_at: Optional[str] = None
        self.source_name = "AWS Price List Query API"
        self.pricing_errors: set[str] = set()
        # The AMI does not reveal the operating system, so EC2 is priced under an explicit assumption
        # that every report states. None leaves EC2 instances unknown.
        self.assumed_operating_system: Optional[str] = "linux"
        self.assumed_operating_system_source = "default"

    def assume_operating_system(self, value: Optional[str]) -> None:
        if value not in ("linux", None):
            raise ValueError("Only linux can be assumed; use none to leave EC2 instances unknown.")
        self.assumed_operating_system = value
        self.assumed_operating_system_source = "--assume-os"

    def _mark_pricing_checked(self) -> None:
        self.pricing_checked_at = datetime.now(timezone.utc)

    def available(self) -> bool:
        """True when this pricing source can answer quotes. Concrete sources override this."""
        return False

    def _catalog_price(
        self,
        service_code: str,
        filters: list[dict[str, str]],
        *,
        units: tuple[str, ...],
    ) -> Optional[CatalogPrice]:
        """Concrete sources read an offline catalog; the base class has no price source."""
        return None

    def on_demand_hourly_quote(
        self, instance_type: str, region: Optional[str] = None
    ) -> Optional[CatalogPrice]:
        """Return a live EC2 Linux/Shared On-Demand hourly catalog quote."""
        region = region or self.region
        return self._catalog_price(
            "AmazonEC2",
            [
                {"Field": "instanceType", "Value": instance_type},
                {"Field": "regionCode", "Value": region},
                {"Field": "productFamily", "Value": "Compute Instance"},
                {"Field": "operation", "Value": "RunInstances"},
                {"Field": "operatingSystem", "Value": "Linux"},
                {"Field": "capacitystatus", "Value": "Used"},
                {"Field": "tenancy", "Value": "Shared"},
                {"Field": "preInstalledSw", "Value": "NA"},
            ],
            units=("Hrs",),
        )

    def on_demand_hourly(
        self, instance_type: str, region: Optional[str] = None
    ) -> Optional[float]:
        """Return the On-Demand USD/hour price for an EC2 instance type."""
        quote = self.on_demand_hourly_quote(instance_type, region)
        return round(quote.amount, 5) if quote and quote.currency == "USD" else None

    def on_demand_monthly(self, instance_type: str, region: Optional[str] = None) -> Optional[float]:
        """Hourly price * 730 (AWS billing convention for a month)."""
        hourly = self.on_demand_hourly(instance_type, region)
        if hourly is None:
            return None
        return round(hourly * 730, 2)

    def rds_on_demand_hourly_quote(
        self,
        instance_type: str,
        region: Optional[str] = None,
        multi_az: bool = False,
        engine: Optional[str] = None,
    ) -> Optional[CatalogPrice]:
        """Return a live RDS instance hourly catalog quote."""
        region = region or self.region
        database_engine = (
            RDS_ENGINE_NAMES.get(engine.lower())
            if isinstance(engine, str)
            else None
        )
        if database_engine is None:
            return None
        deployment = "Multi-AZ" if multi_az else "Single-AZ"
        return self._catalog_price(
            "AmazonRDS",
            [
                {"Field": "instanceType", "Value": instance_type},
                {"Field": "regionCode", "Value": region},
                {"Field": "deploymentOption", "Value": deployment},
                {"Field": "databaseEngine", "Value": database_engine},
            ],
            units=("Hrs",),
        )

    def aurora_instance_hourly_quote(
        self, instance_class: str, region: Optional[str] = None, *, engine: Optional[str] = None,
        io_optimized: bool = False,
    ) -> Optional[CatalogPrice]:
        """Aurora provisioned instance-hour rate; Standard and I/O-Optimized are separate products."""
        database_engine = AURORA_ENGINE_NAMES.get(engine) if isinstance(engine, str) else None
        if database_engine is None:
            return None
        return self._catalog_price(
            "AmazonRDS",
            [
                {"Field": "instanceType", "Value": instance_class},
                {"Field": "regionCode", "Value": region or self.region},
                {"Field": "databaseEngine", "Value": database_engine},
                {"Field": "deploymentOption", "Value": "Single-AZ"},
                {"Field": _KIND_FIELD, "Value": "aurora_instance_io_optimized" if io_optimized else "aurora_instance"},
            ],
            units=("Hrs",),
        )

    def redshift_node_hourly_quote(
        self, node_type: str, region: Optional[str] = None
    ) -> Optional[CatalogPrice]:
        """Return a provisioned Redshift compute-node On-Demand hourly rate."""
        return self._catalog_price(
            "AmazonRedshift",
            [
                {"Field": "regionCode", "Value": region or self.region},
                {"Field": "instanceType", "Value": node_type},
                {"Field": "productFamily", "Value": "Compute Instance"},
                {"Field": "locationType", "Value": "AWS Region"},
                {"Field": "operation", "Value": "RunComputeNode:0001"},
            ],
            units=("Hrs",),
        )

    def opensearch_node_hourly_quote(
        self, node_type: str, region: Optional[str] = None
    ) -> Optional[CatalogPrice]:
        """Return a standard OpenSearch data-node On-Demand hourly rate."""
        return self._catalog_price(
            "AmazonES",
            [
                {"Field": "regionCode", "Value": region or self.region},
                {"Field": "instanceType", "Value": node_type},
                {"Field": "productFamily", "Value": "Amazon OpenSearch Service Instance"},
                {"Field": "locationType", "Value": "AWS Region"},
                {"Field": "operation", "Value": "ESDomain"},
            ],
            units=("Hrs",),
        )

    def rds_on_demand_hourly(
        self,
        instance_type: str,
        region: Optional[str] = None,
        multi_az: bool = False,
        engine: Optional[str] = None,
    ) -> Optional[float]:
        """Return the On-Demand USD/hour price for an RDS DB instance class."""
        quote = self.rds_on_demand_hourly_quote(
            instance_type, region, multi_az, engine
        )
        return round(quote.amount, 5) if quote and quote.currency == "USD" else None

    def rds_on_demand_monthly(
        self,
        instance_type: str,
        region: Optional[str] = None,
        multi_az: bool = False,
        engine: Optional[str] = None,
    ) -> Optional[float]:
        """Hourly RDS price * 730."""
        hourly = self.rds_on_demand_hourly(
            instance_type, region, multi_az, engine
        )
        if hourly is None:
            return None
        return round(hourly * 730, 2)

    def elasticache_on_demand_hourly_quote(
        self,
        node_type: str,
        engine: str,
        region: Optional[str] = None,
    ) -> Optional[CatalogPrice]:
        """Return a supported ElastiCache node's On-Demand hourly quote."""
        cache_engine = (
            ELASTICACHE_ENGINE_NAMES.get(engine.lower())
            if isinstance(engine, str)
            else None
        )
        if cache_engine is None:
            return None
        region = region or self.region
        return self._catalog_price(
            "AmazonElastiCache",
            [
                {"Field": "instanceType", "Value": node_type},
                {"Field": "regionCode", "Value": region},
                {"Field": "cacheEngine", "Value": cache_engine},
                {"Field": "productFamily", "Value": "Cache Instance"},
            ],
            units=("Hrs",),
        )

    def ebs_storage_quote(
        self,
        volume_type: str,
        region: Optional[str] = None,
    ) -> Optional[CatalogPrice]:
        """Return the catalog rate per GB-month for a supported EBS volume type."""
        if not isinstance(volume_type, str):
            return None
        normalized_type = volume_type.lower()
        if normalized_type not in {"gp2", "gp3"}:
            return None
        region = region or self.region
        return self._catalog_price(
            "AmazonEC2",
            [
                {"Field": "regionCode", "Value": region},
                {"Field": "productFamily", "Value": "Storage"},
                {"Field": "volumeApiName", "Value": normalized_type},
            ],
            units=("GB-Mo",),
        )

    def ebs_gp3_iops_quote(self, region: Optional[str] = None) -> Optional[CatalogPrice]:
        """Return the catalog rate per extra provisioned IOPS-month above 3,000 for gp3."""
        return self._catalog_price(
            "AmazonEC2",
            [{"Field": "regionCode", "Value": region or self.region}, {"Field": _KIND_FIELD, "Value": "ebs_gp3_iops"}],
            units=("IOPS-Mo",),
        )

    def ebs_gp3_throughput_quote(self, region: Optional[str] = None) -> Optional[CatalogPrice]:
        """Return the catalog rate per extra provisioned GiBps-month above 125 MiB/s for gp3."""
        return self._catalog_price(
            "AmazonEC2",
            [{"Field": "regionCode", "Value": region or self.region}, {"Field": _KIND_FIELD, "Value": "ebs_gp3_throughput"}],
            units=("GiBps-mo",),
        )

    def ebs_storage_monthly(
        self,
        volume_type: str,
        size_gib: int,
        region: Optional[str] = None,
        *,
        iops: Optional[int] = None,
        throughput: Optional[int] = None,
    ) -> Optional[float]:
        """Estimate gp2/gp3 storage plus any provisioned gp3 IOPS (>3,000) and throughput (>125 MiB/s)."""
        if not isinstance(volume_type, str):
            return None
        if size_gib <= 0:
            return None
        normalized_type = volume_type.lower()
        if normalized_type == "gp3":
            if (
                isinstance(iops, bool) or isinstance(throughput, bool)
                or not isinstance(iops, int) or not isinstance(throughput, int)
                or iops < 3000 or throughput < 125
            ):
                return None
        quote = self.ebs_storage_quote(normalized_type, region)
        if quote is None or quote.currency != "USD":
            return None
        total = quote.amount * size_gib
        if normalized_type == "gp3":
            if iops > 3000:
                iops_quote = self.ebs_gp3_iops_quote(region)
                if iops_quote is None or iops_quote.currency != "USD":
                    return None
                total += iops_quote.amount * (iops - 3000)
            if throughput > 125:
                tp_quote = self.ebs_gp3_throughput_quote(region)
                if tp_quote is None or tp_quote.currency != "USD":
                    return None
                total += tp_quote.amount * ((throughput - 125) / 1024)
        return round(total, 2)

    def nat_gateway_hourly_quote(
        self, region: Optional[str] = None
    ) -> Optional[CatalogPrice]:
        """Return the fixed NAT Gateway hourly charge, excluding data processing."""
        region = region or self.region
        return self._catalog_price(
            "AmazonEC2",
            [
                {"Field": "regionCode", "Value": region},
                {"Field": "productFamily", "Value": "NAT Gateway"},
            ],
            units=("Hrs",),
        )

    def load_balancer_hourly_quote(
        self, load_balancer_type: str, region: Optional[str] = None
    ) -> Optional[CatalogPrice]:
        labels = {"application": "Application", "network": "Network"}
        label = labels.get(load_balancer_type)
        if label is None:
            return None
        return self._catalog_price(
            "AWSELB",
            [
                {"Field": "regionCode", "Value": region or self.region},
                {"Field": "productFamily", "Value": f"Load Balancer-{label}"},
                {"Field": "locationType", "Value": "AWS Region"},
                {"Field": "operation", "Value": f"LoadBalancing:{label}"},
                {"Field": "groupDescription", "Value": f"LoadBalancer hourly usage by {label} Load Balancer"},
            ],
            units=("Hrs",),
        )

    def mq_broker_hourly_quote(
        self,
        host_instance_type: str,
        engine_type: str,
        deployment_mode: str = "SINGLE_INSTANCE",
        region: Optional[str] = None,
    ) -> Optional[CatalogPrice]:
        """Return the On-Demand Amazon MQ broker hourly charge, excluding storage."""
        if not isinstance(host_instance_type, str) or not host_instance_type.startswith("mq."):
            return None
        engine = {"activemq": "ActiveMQ", "rabbitmq": "RabbitMQ"}.get(str(engine_type).lower())
        if engine is None:
            return None
        if deployment_mode == "SINGLE_INSTANCE":
            deployment = "Single-AZ"
        elif (
            (engine == "ActiveMQ" and deployment_mode == "ACTIVE_STANDBY_MULTI_AZ")
            or (engine == "RabbitMQ" and deployment_mode == "CLUSTER_MULTI_AZ")
        ):
            deployment = "Multi-AZ"
        else:
            return None
        region = region or self.region
        return self._catalog_price(
            "AmazonMQ",
            [
                {"Field": "regionCode", "Value": region},
                {"Field": "instanceType", "Value": host_instance_type.removeprefix("mq.")},
                {"Field": "brokerEngine", "Value": engine},
                {"Field": "deploymentOption", "Value": deployment},
                {"Field": "productFamily", "Value": "Broker Instances"},
                {"Field": "locationType", "Value": "AWS Region"},
                {"Field": "operation", "Value": "CreateBroker:0001"},
            ],
            units=("Hrs",),
        )

    def fixed_fee_quote(self, kind: str, region: Optional[str] = None) -> Optional[CatalogPrice]:
        """The single catalog price of a fixed-fee product (see ``FIXED_FEE_PRODUCTS``), or None."""
        product = FIXED_FEE_PRODUCTS.get(kind)
        if product is None:
            return None
        service_code, _family, _usage, unit = product
        return self._catalog_price(
            service_code,
            [{"Field": "regionCode", "Value": region or self.region}, {"Field": _KIND_FIELD, "Value": kind}],
            units=(unit,),
        )

    def public_ipv4_hourly_quote(
        self, region: Optional[str] = None
    ) -> Optional[CatalogPrice]:
        """Return the public IPv4 address hourly charge for an AWS-owned address."""
        region = region or self.region
        return self._catalog_price(
            "AmazonVPC",
            [
                {"Field": "regionCode", "Value": region},
                {"Field": "group", "Value": "VPCPublicIPv4Address"},
            ],
            units=("Hrs",),
        )

    def nat_gateway_monthly_base(self, region: Optional[str] = None) -> Optional[float]:
        """Return 730 hours of NAT Gateway fixed hourly charge, excluding traffic."""
        quote = self.nat_gateway_hourly_quote(region)
        if quote is None or quote.currency != "USD":
            return None
        return round(quote.amount * 730, 2)


class PublicCatalogPricing(AWSPricing):
    def catalog_regions(self) -> frozenset[str] | None:
        """Regions present in the loaded catalog, or None before a catalog is loaded."""
        catalog = getattr(self, "_catalog", None)
        if not isinstance(catalog, dict):
            return None
        return frozenset(catalog.get("source_publication_dates", {}))

    """Credential-free prices from the project's compact public AWS catalog."""

    source_name = "AWS public Price List catalog"

    def __init__(
        self,
        region: str = DEFAULT_REGION,
        *,
        catalog_url: str = PUBLIC_CATALOG_URL,
        cache_dir: Optional[Path] = None,
        offline: bool = False,
    ) -> None:
        super().__init__(region=region)
        self.source_name = type(self).source_name
        self.catalog_url = os.environ.get(
            "OPTIMIZEMYCOSTS_AWS_CATALOG_URL", catalog_url
        )
        cache_root = cache_dir or Path(
            os.environ.get(
                "XDG_CACHE_HOME",
                str(Path.home() / ".cache"),
            )
        )
        self.cache_path = cache_root / "optimizemycosts" / "aws-price-catalog.json.gz"
        self._catalog: Optional[dict] = None
        self.offline = offline

    def _read_catalog(self, compressed: bytes) -> dict:
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(compressed), mode="rb") as stream:
                raw = stream.read(PUBLIC_CATALOG_MAX_UNCOMPRESSED_BYTES + 1)
            if len(raw) > PUBLIC_CATALOG_MAX_UNCOMPRESSED_BYTES:
                raise ValueError(
                    "Public price catalog exceeded the uncompressed size limit."
                )
            catalog = json.loads(raw)
        except (OSError, EOFError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid compressed public AWS price catalog.") from exc
        if (
            not isinstance(catalog, dict)
            or catalog.get("schema_version") != 1
            or not isinstance(catalog.get("prices"), list)
            or not isinstance(catalog.get("source_publication_dates"), dict)
        ):
            raise ValueError("Unsupported public AWS price catalog schema.")
        return catalog

    def _checksum_matches(self, compressed: bytes) -> bool:
        expected = os.environ.get("OPTIMIZEMYCOSTS_AWS_CATALOG_SHA256")
        if not expected:
            return True
        actual = hashlib.sha256(compressed).hexdigest()
        return actual.lower() == expected.strip().lower()

    def _load_catalog(self) -> bool:
        if self._catalog is not None:
            return True

        if self.offline:
            try:
                compressed = (
                    files("optimizemycosts")
                    .joinpath("data/aws-price-catalog.json.gz")
                    .read_bytes()
                )
                if not self._checksum_matches(compressed):
                    raise ValueError("Bundled public AWS price catalog checksum mismatch.")
                catalog = self._read_catalog(compressed)
                checked_at = datetime.fromisoformat(
                    catalog["generated_at"].replace("Z", "+00:00")
                )
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                self.pricing_errors.add("PublicCatalog")
                return False
            if self.region not in catalog["source_publication_dates"]:
                self.pricing_errors.add("PublicCatalogRegion")
                return False
            self._catalog = catalog
            self.pricing_checked_at = checked_at
            self.catalog_published_at = catalog["source_publication_dates"][self.region]
            return True

        cached_catalog = None
        cache_mtime = None
        try:
            cache_mtime = datetime.fromtimestamp(
                self.cache_path.stat().st_mtime, timezone.utc
            )
            cached_bytes = self.cache_path.read_bytes()
            if self._checksum_matches(cached_bytes):
                cached_catalog = self._read_catalog(cached_bytes)
            else:
                cached_catalog = None
        except (OSError, ValueError):
            cached_catalog = None

        now = datetime.now(timezone.utc)
        if (
            cached_catalog is not None
            and cache_mtime is not None
            and now - cache_mtime < PUBLIC_CATALOG_CACHE_TTL
        ):
            if self.region not in cached_catalog["source_publication_dates"]:
                self.pricing_errors.add("PublicCatalogRegion")
                return False
            self._catalog = cached_catalog
            self.pricing_checked_at = cache_mtime
            self.catalog_published_at = cached_catalog[
                "source_publication_dates"
            ].get(self.region)
            return True

        try:
            chunks: list[bytes] = []
            total_bytes = 0
            with httpx.stream(
                "GET",
                self.catalog_url,
                follow_redirects=True,
                timeout=30.0,
            ) as response:
                response.raise_for_status()
                for chunk in response.iter_raw():
                    total_bytes += len(chunk)
                    if total_bytes > PUBLIC_CATALOG_MAX_BYTES:
                        raise ValueError("Public price catalog exceeded the download size limit.")
                    chunks.append(chunk)
            compressed = b"".join(chunks)
            if not self._checksum_matches(compressed):
                raise ValueError("Public AWS price catalog checksum mismatch.")
            catalog = self._read_catalog(compressed)
            if self.region not in catalog["source_publication_dates"]:
                self.pricing_errors.add("PublicCatalogRegion")
                return False
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.cache_path.with_suffix(".tmp")
            temp_path.write_bytes(compressed)
            os.replace(temp_path, self.cache_path)
            self._catalog = catalog
            self.catalog_published_at = catalog["source_publication_dates"].get(self.region)
            self._mark_pricing_checked()
            return True
        except (httpx.HTTPError, OSError, ValueError):
            if cached_catalog is None:
                try:
                    bundled_bytes = (
                        files("optimizemycosts")
                        .joinpath("data/aws-price-catalog.json.gz")
                        .read_bytes()
                    )
                    if not self._checksum_matches(bundled_bytes):
                        raise ValueError("Bundled public AWS price catalog checksum mismatch.")
                    cached_catalog = self._read_catalog(bundled_bytes)
                    cache_mtime = datetime.fromisoformat(
                        cached_catalog["generated_at"].replace("Z", "+00:00")
                    )
                except (OSError, ValueError, KeyError, TypeError):
                    self.pricing_errors.add("PublicCatalog")
                    return False
            self._catalog = cached_catalog
            self.pricing_checked_at = cache_mtime
            self.catalog_published_at = cached_catalog[
                "source_publication_dates"
            ].get(self.region)
            self.pricing_errors.add(
                "PublicCatalogStaleCache"
                if self.cache_path.is_file()
                else "PublicCatalogBundledFallback"
            )
            if self.catalog_published_at is None:
                self.pricing_errors.add("PublicCatalogRegion")
                return False
            return True

    def available(self) -> bool:
        return self._load_catalog()

    def load_balancer_hourly_quote(
        self, load_balancer_type: str, region: Optional[str] = None
    ) -> Optional[CatalogPrice]:
        families = {
            "application": "Load Balancer-Application",
            "network": "Load Balancer-Network",
        }
        family = families.get(load_balancer_type)
        if family is None:
            return None
        return self._catalog_price(
            "AWSELB",
            [
                {"Field": "regionCode", "Value": region or self.region},
                {"Field": "productFamily", "Value": family},
            ],
            units=("Hrs",),
        )

    def eks_standard_cluster_hourly_quote(
        self, region: Optional[str] = None
    ) -> Optional[CatalogPrice]:
        return self._catalog_price(
            "AmazonEKS",
            [
                {"Field": "regionCode", "Value": region or self.region},
                {"Field": "productFamily", "Value": "Compute"},
            ],
            units=("Hrs",),
        )

    def fargate_hourly_quote(
        self,
        cpu_units: int,
        memory_mib: int,
        architecture: str = "X86_64",
        region: Optional[str] = None,
    ) -> Optional[CatalogPrice]:
        if not self._load_catalog() or self._catalog is None:
            return None
        return self._fargate_catalog_quote(
            self._catalog, cpu_units, memory_mib, architecture, region
        )

    def _fargate_catalog_quote(
        self,
        catalog: dict,
        cpu_units: int,
        memory_mib: int,
        architecture: str,
        region: Optional[str],
    ) -> Optional[CatalogPrice]:
        if cpu_units <= 0 or memory_mib <= 0:
            return None
        normalized_architecture = architecture.upper()
        if normalized_architecture not in {"X86_64", "ARM64"}:
            return None
        region = region or self.region
        kind_prefix = "fargate_arm" if normalized_architecture == "ARM64" else "fargate_x86"
        cpu_rows = []
        memory_rows = []
        for row in catalog["prices"]:
            if not isinstance(row, dict):
                continue
            if row.get("regionCode") is not None:
                continue
            attrs = row.get("attributes") or {}
            if attrs.get("regionCode") != region:
                continue
            kind = row.get("kind")
            if kind == f"{kind_prefix}_vcpu":
                cpu_rows.append(row)
            elif kind == f"{kind_prefix}_memory":
                memory_rows.append(row)
        if not cpu_rows or not memory_rows:
            return None
        cpu_prices = {float(row["amount"]) for row in cpu_rows if row.get("currency") == "USD"}
        memory_prices = {float(row["amount"]) for row in memory_rows if row.get("currency") == "USD"}
        if len(cpu_prices) != 1 or len(memory_prices) != 1:
            return None
        cpu_amount = cpu_prices.pop()
        memory_amount = memory_prices.pop()
        vcpu = cpu_units / 1024
        memory_gib = memory_mib / 1024
        amount = (cpu_amount * vcpu) + (memory_amount * memory_gib)
        cpu_row = cpu_rows[0]
        memory_row = memory_rows[0]
        effective_dates = [
            row.get("effective_date")
            for row in (cpu_row, memory_row)
            if row.get("effective_date")
        ]
        return CatalogPrice(
            amount=amount,
            currency="USD",
            unit="Hrs",
            effective_date=max(effective_dates, default=None),
            description=f"Fargate {normalized_architecture} CPU and memory",
            sku=f"{cpu_row['sku']},{memory_row['sku']}",
            source=self.source_name,
            catalog_publication_date=self.catalog_published_at,
        )

    def _catalog_price(
        self,
        service_code: str,
        filters: list[dict[str, str]],
        *,
        units: tuple[str, ...],
    ) -> Optional[CatalogPrice]:
        if not self._load_catalog() or self._catalog is None:
            return None
        return self._find_catalog_price(self._catalog, service_code, filters, units=units)

    def catalog_rows(self, kind: str) -> list[dict]:
        """Every bundled catalog row of one kind. Used to compare the catalog with independent evidence."""
        if not self._load_catalog() or self._catalog is None:
            return []
        return [row for row in self._catalog["prices"] if isinstance(row, dict) and row.get("kind") == kind]

    def _candidate_rows(self, catalog: dict, kind: str, filters: list[dict[str, str]]) -> list:
        """Rows that can match the filters. The index only narrows the scan by region and instance
        type; every attribute filter is still applied to each returned row."""
        region = next((item["Value"] for item in filters if item["Field"] == "regionCode"), None)
        instance_type = next((item["Value"] for item in filters if item["Field"] == "instanceType"), None)
        if region is None:
            return [row for row in catalog["prices"] if isinstance(row, dict) and row.get("kind") == kind]
        cached = getattr(self, "_row_index", None)
        if cached is None or cached[0] is not catalog:
            index: dict[tuple[str, str], dict[str | None, list]] = {}
            for row in catalog["prices"]:
                if not isinstance(row, dict) or not isinstance(row.get("attributes"), dict):
                    continue
                attributes = row["attributes"]
                index.setdefault((row.get("kind"), attributes.get("regionCode")), {}).setdefault(
                    attributes.get("instanceType"), []
                ).append(row)
            cached = (catalog, index)
            self._row_index = cached
        by_type = cached[1].get((kind, region), {})
        if instance_type is not None:
            return by_type.get(instance_type, [])
        return [row for rows in by_type.values() for row in rows]

    def _find_catalog_price(
        self,
        catalog: dict,
        service_code: str,
        filters: list[dict[str, str]],
        *,
        units: tuple[str, ...],
    ) -> Optional[CatalogPrice]:
        kind_by_service = {
            "AmazonEC2": {
                "Compute Instance": "ec2_instance",
                "Storage": "ebs_storage",
                "NAT Gateway": "nat_gateway",
            },
            "AmazonRDS": {"Database Instance": "rds_instance"},
            "AmazonElastiCache": {"Cache Instance": "elasticache_instance"},
            "AmazonECS": {"Compute": "fargate"},
            "AWSELB": {
                "Load Balancer-Application": "alb_hourly",
                "Load Balancer-Network": "nlb_hourly",
            },
            "AmazonEKS": {"Compute": "eks_standard_cluster"},
            "AmazonRedshift": {"Compute Instance": "redshift_node"},
            "AmazonES": {"Amazon OpenSearch Service Instance": "opensearch_node"},
            "AmazonMQ": {"Broker Instances": "mq_broker"},
        }
        family_filter = next(
            (item["Value"] for item in filters if item["Field"] == "productFamily"),
            None,
        )
        group_filter = next(
            (item["Value"] for item in filters if item["Field"] == "group"),
            None,
        )
        expected_kind = kind_by_service.get(service_code, {}).get(
            family_filter or group_filter
        )
        if service_code == "AmazonVPC" and group_filter == "VPCPublicIPv4Address":
            expected_kind = "public_ipv4"
        if service_code == "AmazonRDS":
            expected_kind = "rds_instance"
        kind_filter = next((item["Value"] for item in filters if item["Field"] == _KIND_FIELD), None)
        if kind_filter is not None:
            fixed = FIXED_FEE_PRODUCTS.get(kind_filter)
            expected_kind = kind_filter if fixed is not None and fixed[0] == service_code else None
            if kind_filter in AURORA_KINDS and service_code == "AmazonRDS":
                expected_kind = kind_filter
        if expected_kind is None:
            return None

        candidates: list[CatalogPrice] = []
        usage_by_sku: dict[str, str] = {}
        for row in self._candidate_rows(catalog, expected_kind, filters):
            if not isinstance(row, dict) or row.get("kind") != expected_kind:
                continue
            if row.get("unit") not in units or row.get("currency") != "USD":
                continue
            attributes = row.get("attributes")
            if not isinstance(attributes, dict) or any(
                attributes.get(item["Field"]) != item["Value"]
                for item in filters
                if item["Field"] not in {"productFamily", _KIND_FIELD}
            ):
                continue
            usage_type = str(attributes.get("usagetype", ""))
            if expected_kind == "nat_gateway" and not _ZONAL_NAT_HOURS.fullmatch(usage_type):
                # Regional, Transit Gateway and Cloud WAN NAT variants are different products.
                continue
            try:
                amount = float(row["amount"])
            except (KeyError, TypeError, ValueError):
                continue
            if not isfinite(amount) or amount < 0:
                continue
            usage_by_sku[str(row.get("sku", ""))] = usage_type
            candidates.append(
                CatalogPrice(
                    amount=amount,
                    currency="USD",
                    unit=str(row["unit"]),
                    effective_date=row.get("effective_date"),
                    description=str(row.get("description", "")),
                    sku=str(row.get("sku", "")),
                    source=self.source_name,
                    catalog_publication_date=row.get("source_publication_date") or self.catalog_published_at,
                )
            )

        if not candidates or len({candidate.amount for candidate in candidates}) != 1:
            return None
        if expected_kind == "public_ipv4":
            # In-use and idle addresses are separate SKUs. Require both at the same rate and
            # report the in-use SKU deterministically instead of an arbitrary tie winner.
            kinds = {_ipv4_usage_kind(usage_by_sku.get(candidate.sku, "")) for candidate in candidates}
            if kinds != {"in-use", "idle"}:
                return None
            candidates = [
                candidate for candidate in candidates
                if _ipv4_usage_kind(usage_by_sku.get(candidate.sku, "")) == "in-use"
            ]
        return max(candidates, key=lambda candidate: candidate.effective_date or "")

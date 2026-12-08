"""Use distributed SQLite shards with existing regional cost models."""

from __future__ import annotations

from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import Optional

from optimizemycosts.config import DEFAULT_REGION
from optimizemycosts.pricing.aws import (
    PUBLIC_CATALOG_URL,
    CatalogPrice,
    PublicCatalogPricing,
    _KIND_FIELD,
)
from optimizemycosts.pricing.catalog_builder import GLOBAL_FIXED_FEE_KINDS
from optimizemycosts.pricing.catalog_distribution import open_distributed_catalog
from optimizemycosts.pricing.offer_catalog import OfferCatalogError
from optimizemycosts.pricing.regional import RegionalCatalogPricing

DEFAULT_DISTRIBUTED_CATALOG_URL = (
    "oci+https://ghcr.io/kaanthealien/optimizemycosts-aws-catalog:latest"
)


class DistributedCatalogPricing(RegionalCatalogPricing):
    source_name = "Distributed AWS public Price List"

    def __init__(
        self, url: str = DEFAULT_DISTRIBUTED_CATALOG_URL, region: str = DEFAULT_REGION, *,
        cache_dir: Path | None = None, offline: bool = False,
    ) -> None:
        self.distribution = open_distributed_catalog(url, cache_dir=cache_dir, offline=offline)
        super().__init__(region=region, cache_dir=self.distribution.cache_dir, offline=True)

    def _regional_catalog(self, service: str, region: str) -> dict | None:
        key = (service, region)
        if key in self._failed_keys:
            return None
        if self._active_key == key and self._active_catalog is not None:
            return self._active_catalog
        try:
            self.distribution.fetch(service, region)
        except OfferCatalogError as exc:
            self.pricing_errors.add(f"DistributedCatalogUnavailable:{service}:{region}:{exc}")
            self._failed_keys.add(key)
            return None
        if self.distribution.warnings:
            self.pricing_errors.update(self.distribution.warnings)
        return super()._regional_catalog(service, region)


class HybridCatalogPricing(PublicCatalogPricing):
    """Use the bundled catalog locally by default; optionally pull missing OCI shards on consent or --fetch."""

    def __init__(
        self,
        region: str = DEFAULT_REGION,
        *,
        catalog_url: str = PUBLIC_CATALOG_URL,
        distributed_catalog_url: str = DEFAULT_DISTRIBUTED_CATALOG_URL,
        cache_dir: Path | None = None,
        offline: bool = False,
        allow_fetch: bool = False,
        confirm_fetch: Callable[[str, str], bool] | None = None,
    ) -> None:
        # Never make silent network calls to refresh the compact public catalog unless allow_fetch=True.
        super().__init__(
            region=region,
            catalog_url=catalog_url,
            cache_dir=cache_dir,
            offline=offline or not allow_fetch,
        )
        self.strict_offline = offline
        self.allow_fetch = allow_fetch and not offline
        self.confirm_fetch = None if (offline or allow_fetch) else confirm_fetch
        self._cache_dir = cache_dir
        self.distributed_catalog_url = distributed_catalog_url
        self._distributed_cached: DistributedCatalogPricing | None = None
        self._distributed_online: DistributedCatalogPricing | None = None
        self._distributed_init_failed = False
        self._approved_keys: set[tuple[str, str]] = set()
        self._declined_keys: set[tuple[str, str]] = set()
        self.fetch_required: set[tuple[str, str]] = set()
        self._bundled_coverage: tuple[dict, frozenset[tuple[str, str]]] | None = None

    def _bundled_covers(self, region: str, kind_filter: str | None, service_code: str) -> bool:
        if self._catalog is None:
            return False
        if self._bundled_coverage is None or self._bundled_coverage[0] is not self._catalog:
            pairs = frozenset(
                (str(row.get("kind", "")), str(row.get("attributes", {}).get("regionCode", "")))
                for row in self._catalog.get("prices", [])
                if isinstance(row, dict) and isinstance(row.get("attributes"), dict)
            )
            self._bundled_coverage = (self._catalog, pairs)
        pairs = self._bundled_coverage[1]
        if kind_filter is not None:
            return (kind_filter, region) in pairs
        service_kinds = {
            "AmazonEC2": ("ec2_instance", "ebs_storage", "nat_gateway"),
            "AmazonRDS": ("rds_instance", "aurora_instance", "aurora_instance_io_optimized"),
            "AmazonElastiCache": ("elasticache_instance",),
            "AmazonECS": ("fargate_x86_vcpu", "fargate_arm_vcpu"),
            "AmazonVPC": ("public_ipv4", "vpc_interface_endpoint", "vpn_connection", "transit_gateway_vpc_attachment"),
            "AWSELB": ("alb_hourly", "nlb_hourly"),
            "AmazonEKS": ("eks_standard_cluster",),
            "AmazonRedshift": ("redshift_node",),
            "AmazonES": ("opensearch_node",),
            "AmazonMQ": ("mq_broker",),
        }.get(service_code, ())
        return any((kind, region) in pairs for kind in service_kinds)

    def _get_distributed(self, *, online: bool) -> DistributedCatalogPricing | None:
        if online and self._distributed_online is not None:
            return self._distributed_online
        if not online and self._distributed_cached is not None:
            return self._distributed_cached
        if self._distributed_init_failed:
            return None
        try:
            client = DistributedCatalogPricing(
                self.distributed_catalog_url,
                region=self.region,
                cache_dir=self._cache_dir,
                offline=not online,
            )
        except OfferCatalogError as exc:
            self._distributed_init_failed = True
            self.pricing_errors.add(f"DistributedCatalogUnavailable:{exc}")
            return None
        if online:
            self._distributed_online = client
        else:
            self._distributed_cached = client
        return client

    def _has_cached_distributed_index(self) -> bool:
        distributed = self._get_distributed(online=False)
        if distributed is None:
            return False
        cache_dir = distributed.distribution.cache_dir
        return (cache_dir / "oci-index.json").is_file() or (cache_dir / "manifest.json").is_file()

    def _load_bundled_catalog_any_region(self) -> bool:
        if self._catalog is not None:
            return True
        if super()._load_catalog():
            return True
        if "PublicCatalogRegion" not in self.pricing_errors:
            return False
        try:
            compressed = (
                files("optimizemycosts")
                .joinpath("data/aws-price-catalog.json.gz")
                .read_bytes()
            )
            if not self._checksum_matches(compressed):
                return False
            self._catalog = self._read_catalog(compressed)
            return True
        except (OSError, ValueError):
            return False

    def available(self) -> bool:
        if super()._load_catalog():
            return True
        if "PublicCatalogRegion" in self.pricing_errors:
            if not self.strict_offline or self._has_cached_distributed_index():
                self._load_bundled_catalog_any_region()
                self.pricing_errors.discard("PublicCatalogRegion")
                return True
        return False

    def _sync_distributed_state(
        self, distributed: DistributedCatalogPricing, quote: Optional[CatalogPrice]
    ) -> None:
        if distributed.pricing_errors:
            self.pricing_errors.update(distributed.pricing_errors)
        if quote is not None and self.catalog_published_at is None:
            self.catalog_published_at = quote.catalog_publication_date
        if distributed.pricing_checked_at is not None and self.pricing_checked_at is None:
            self.pricing_checked_at = distributed.pricing_checked_at

    def _authorize_fetch(self, service_code: str, location: str) -> bool:
        if self.strict_offline:
            return False
        if self.allow_fetch:
            return True
        key = (service_code, location)
        if key in self._approved_keys:
            return True
        if key in self._declined_keys:
            return False
        if self.confirm_fetch is not None:
            if self.confirm_fetch(service_code, location):
                self._approved_keys.add(key)
                return True
            self._declined_keys.add(key)
            self.fetch_required.add(key)
            return False
        self._declined_keys.add(key)
        self.fetch_required.add(key)
        return False

    def _query_distributed(
        self,
        service_code: str,
        location: str,
        lookup: Callable[[DistributedCatalogPricing], Optional[CatalogPrice]],
    ) -> Optional[CatalogPrice]:
        # Always check the local OCI cache first with zero network access.
        if self._has_cached_distributed_index():
            cached = self._get_distributed(online=False)
            if cached is not None:
                before = set(cached.pricing_errors)
                quote = lookup(cached)
                if quote is not None:
                    self._sync_distributed_state(cached, quote)
                    return quote
                # If we are strictly offline, propagate cache errors; otherwise fall through to fetch check.
                if self.strict_offline:
                    self._sync_distributed_state(cached, None)
                    return None
                cached.pricing_errors = before
                cached._failed_keys.discard((service_code, location))

        if not self._authorize_fetch(service_code, location):
            return None

        distributed = self._get_distributed(online=True)
        if distributed is None:
            return None
        quote = lookup(distributed)
        self._sync_distributed_state(distributed, quote)
        return quote

    def _catalog_price(
        self,
        service_code: str,
        filters: list[dict[str, str]],
        *,
        units: tuple[str, ...],
    ) -> Optional[CatalogPrice]:
        region = next(
            (item["Value"] for item in filters if item["Field"] == "regionCode"),
            self.region,
        )
        kind_filter = next(
            (item["Value"] for item in filters if item["Field"] == _KIND_FIELD),
            None,
        )
        if self._load_bundled_catalog_any_region() and self._catalog is not None:
            if region in self._catalog["source_publication_dates"]:
                quote = self._find_catalog_price(self._catalog, service_code, filters, units=units)
                if quote is not None:
                    return quote
                if self._bundled_covers(region, kind_filter, service_code):
                    return None

        location = "aws-other" if kind_filter in GLOBAL_FIXED_FEE_KINDS else region
        return self._query_distributed(
            service_code,
            location,
            lambda client: client._catalog_price(service_code, filters, units=units),
        )

    def fargate_hourly_quote(
        self,
        cpu_units: int,
        memory_mib: int,
        architecture: str = "X86_64",
        region: Optional[str] = None,
    ) -> Optional[CatalogPrice]:
        target_region = region or self.region
        if self._load_bundled_catalog_any_region() and self._catalog is not None:
            if target_region in self._catalog["source_publication_dates"]:
                return self._fargate_catalog_quote(
                    self._catalog, cpu_units, memory_mib, architecture, target_region
                )
        return self._query_distributed(
            "AmazonECS",
            target_region,
            lambda client: client.fargate_hourly_quote(
                cpu_units, memory_mib, architecture, target_region
            ),
        )

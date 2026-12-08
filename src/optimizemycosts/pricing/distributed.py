"""Use distributed SQLite shards with existing regional cost models."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path
from typing import Optional

from optimizemycosts.config import DEFAULT_REGION
from optimizemycosts.pricing.aws import PUBLIC_CATALOG_URL, CatalogPrice, PublicCatalogPricing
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
    """Use the bundled/public catalog first, falling back to a distributed OCI catalog for other regions."""

    def __init__(
        self,
        region: str = DEFAULT_REGION,
        *,
        catalog_url: str = PUBLIC_CATALOG_URL,
        distributed_catalog_url: str = DEFAULT_DISTRIBUTED_CATALOG_URL,
        cache_dir: Path | None = None,
        offline: bool = False,
    ) -> None:
        super().__init__(
            region=region,
            catalog_url=catalog_url,
            cache_dir=cache_dir,
            offline=offline,
        )
        self._cache_dir = cache_dir
        self.distributed_catalog_url = distributed_catalog_url
        self._distributed: DistributedCatalogPricing | None = None
        self._distributed_init_failed = False

    def _get_distributed(self) -> DistributedCatalogPricing | None:
        if self._distributed is not None:
            return self._distributed
        if self._distributed_init_failed:
            return None
        try:
            self._distributed = DistributedCatalogPricing(
                self.distributed_catalog_url,
                region=self.region,
                cache_dir=self._cache_dir,
                offline=self.offline,
            )
        except OfferCatalogError as exc:
            self._distributed_init_failed = True
            self.pricing_errors.add(f"DistributedCatalogUnavailable:{exc}")
            return None
        return self._distributed

    def _has_cached_distributed_index(self) -> bool:
        distributed = self._get_distributed()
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
            if not self.offline or self._has_cached_distributed_index():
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
        if self._load_bundled_catalog_any_region() and self._catalog is not None:
            if region in self._catalog["source_publication_dates"]:
                return self._find_catalog_price(self._catalog, service_code, filters, units=units)
        if self.offline and not self._has_cached_distributed_index():
            return None
        distributed = self._get_distributed()
        if distributed is None:
            return None
        quote = distributed._catalog_price(service_code, filters, units=units)
        self._sync_distributed_state(distributed, quote)
        return quote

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
        if self.offline and not self._has_cached_distributed_index():
            return None
        distributed = self._get_distributed()
        if distributed is None:
            return None
        quote = distributed.fargate_hourly_quote(
            cpu_units, memory_mib, architecture, target_region
        )
        self._sync_distributed_state(distributed, quote)
        return quote

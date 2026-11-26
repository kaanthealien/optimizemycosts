"""Use distributed SQLite shards with existing regional cost models."""

from __future__ import annotations

from pathlib import Path

from optimizemycosts.config import DEFAULT_REGION
from optimizemycosts.pricing.catalog_distribution import open_distributed_catalog
from optimizemycosts.pricing.offer_catalog import OfferCatalogError
from optimizemycosts.pricing.regional import RegionalCatalogPricing


class DistributedCatalogPricing(RegionalCatalogPricing):
    source_name = "Distributed AWS public Price List"

    def __init__(
        self, url: str, region: str = DEFAULT_REGION, *,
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

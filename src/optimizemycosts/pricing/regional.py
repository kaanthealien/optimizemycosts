"""On-demand, credential-free AWS regional offer catalog."""

from __future__ import annotations

import gzip
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx
import ijson

from optimizemycosts.config import DEFAULT_REGION
from optimizemycosts.pricing.aws import (
    PUBLIC_CATALOG_CACHE_TTL,
    CatalogPrice,
    PublicCatalogPricing,
    _KIND_FIELD,
)
from optimizemycosts.pricing.catalog_builder import GLOBAL_FIXED_FEE_KINDS, _extract_region
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError

_SERVICES = frozenset({
    "AmazonEC2", "AmazonRDS", "AmazonElastiCache", "AmazonECS",
    "AmazonVPC", "AWSELB", "AmazonEKS", "AmazonRedshift", "AmazonES",
    "AmazonMQ", "awskms", "AWSSecretsManager", "AmazonCloudWatch",
    "AmazonRoute53", "awswaf", "AmazonDynamoDB",
})
_REGION = re.compile(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+")
_GLOBAL_LOCATIONS = frozenset({"aws-other"})
_MAX_OFFER_BYTES = 2 * 1024 * 1024 * 1024


class RegionalCatalogPricing(PublicCatalogPricing):
    """Load one supported AWS service and region at a time."""

    source_name = "AWS regional public Price List"

    def __init__(
        self,
        region: str = DEFAULT_REGION,
        *,
        cache_dir: Optional[Path] = None,
        offline: bool = False,
    ) -> None:
        super().__init__(region=region, cache_dir=cache_dir, offline=offline)
        self.regional_cache_dir = self.cache_path.parent / "regional-v1"
        self._active_key: tuple[str, str] | None = None
        self._active_catalog: dict | None = None
        self._failed_keys: set[tuple[str, str]] = set()
        self._failed_refresh_keys: set[tuple[str, str]] = set()
        self.publication_dates: set[str] = set()

    def available(self) -> bool:
        # A lazy source can only determine availability when a quote is requested.
        return True

    def clear_cache(self) -> None:
        self._active_key = None
        self._active_catalog = None
        self._failed_keys.clear()
        self._failed_refresh_keys.clear()

    def _use_catalog(self, key: tuple[str, str], catalog: dict, checked_at: datetime) -> dict:
        self._active_key = key
        self._active_catalog = catalog
        self.pricing_checked_at = checked_at
        self.catalog_published_at = catalog["source_publication_dates"][key[1]]
        self.publication_dates.add(self.catalog_published_at)
        return catalog

    def _regional_catalog(self, service: str, region: str) -> dict | None:
        if service not in _SERVICES or not (_REGION.fullmatch(region) or region in _GLOBAL_LOCATIONS):
            self.pricing_errors.add(f"RegionalCatalogInvalid:{service}:{region}")
            return None
        key = (service, region)
        if key in self._failed_keys:
            return None
        if self._active_key == key and self._active_catalog is not None:
            return self._active_catalog

        cache_path = self.regional_cache_dir / service / f"{region}.json.gz"
        cached = None
        checked_at = None
        try:
            cache_mtime = datetime.fromtimestamp(cache_path.stat().st_mtime, timezone.utc)
            candidate = self._read_catalog(cache_path.read_bytes())
            if (
                candidate.get("offer_service") != service
                or not isinstance(candidate["source_publication_dates"].get(region), str)
                or not candidate["source_publication_dates"][region]
                or not candidate["prices"]
            ):
                raise ValueError("Invalid regional catalog cache.")
            cached = candidate
            checked_at = cache_mtime
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.pricing_errors.add(f"RegionalCatalogInvalidCache:{service}:{region}")

        now = datetime.now(timezone.utc)
        if cached is not None and checked_at is not None:
            if self.offline or key in self._failed_refresh_keys or now - checked_at < PUBLIC_CATALOG_CACHE_TTL:
                if self.offline and now - checked_at >= PUBLIC_CATALOG_CACHE_TTL:
                    self.pricing_errors.add(f"RegionalCatalogStale:{service}:{region}")
                return self._use_catalog(key, cached, checked_at)

        shared = OfferCatalog(
            cache_dir=self.cache_path.parent.parent,
            offline=self.offline or key in self._failed_refresh_keys,
        )
        try:
            modeled = shared.modeled_prices(service, region)
        except OfferCatalogError:
            self.pricing_errors.add(f"RegionalCatalogInvalidSharedCache:{service}:{region}")
            modeled = None
        if modeled is not None:
            rows, published_at, shared_checked_at = modeled
            if rows:
                if shared.warnings:
                    self.pricing_errors.add(f"RegionalCatalogStale:{service}:{region}")
                return self._use_catalog(
                    key,
                    {
                        "schema_version": 1,
                        "source_publication_dates": {region: published_at},
                        "prices": rows,
                    },
                    shared_checked_at,
                )

        if self.offline:
            self.pricing_errors.add(f"RegionalCatalogUnavailable:{service}:{region}")
            self._failed_keys.add(key)
            return None

        raw_path = None
        output_path = None
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=cache_path.parent, delete=False) as raw:
                raw_path = Path(raw.name)
                url = (
                    "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/"
                    f"{service}/current/{region}/index.json"
                )
                total = 0
                with httpx.stream("GET", url, follow_redirects=False, timeout=60.0) as response:
                    response.raise_for_status()
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > _MAX_OFFER_BYTES:
                            raise ValueError("AWS offer exceeds download size limit.")
                        raw.write(chunk)
            offer_service = None
            with raw_path.open("rb") as stream:
                for prefix, event, value in ijson.parse(stream):
                    if prefix == "offerCode" and event == "string":
                        offer_service = value
            if offer_service != service:
                raise ValueError("AWS offer service does not match request.")
            rows, published_at = _extract_region(raw_path, region)
            if not rows or not isinstance(published_at, str) or not published_at:
                raise ValueError("AWS offer has no supported regional prices.")
            catalog = {
                "schema_version": 1,
                "generated_at": published_at,
                "source": "AWS public Price List offer files",
                "offer_service": service,
                "source_publication_dates": {region: published_at},
                "prices": rows,
            }
            compressed = gzip.compress(
                json.dumps(catalog, separators=(",", ":"), ensure_ascii=True).encode(),
                mtime=0,
            )
            with tempfile.NamedTemporaryFile(dir=cache_path.parent, delete=False) as output:
                output_path = Path(output.name)
                output.write(compressed)
            os.replace(output_path, cache_path)
            output_path = None
            return self._use_catalog(key, catalog, now)
        except (httpx.HTTPError, OSError, ValueError, ijson.JSONError) as exc:
            reason = (
                f"HTTP-{exc.response.status_code}"
                if isinstance(exc, httpx.HTTPStatusError)
                else type(exc).__name__
            )
            if cached is not None and checked_at is not None:
                self._failed_refresh_keys.add(key)
                self.pricing_errors.add(
                    f"RegionalCatalogRefreshFailed:{service}:{region}:{reason}"
                )
                return self._use_catalog(key, cached, checked_at)
            shared.offline = True
            try:
                stale_modeled = shared.modeled_prices(service, region)
            except OfferCatalogError:
                self.pricing_errors.add(f"RegionalCatalogInvalidSharedCache:{service}:{region}")
                stale_modeled = None
            if stale_modeled is not None:
                rows, published_at, shared_checked_at = stale_modeled
                if rows:
                    self._failed_refresh_keys.add(key)
                    self.pricing_errors.add(
                        f"RegionalCatalogRefreshFailed:{service}:{region}:{reason}"
                    )
                    return self._use_catalog(
                        key,
                        {"source_publication_dates": {region: published_at}, "prices": rows},
                        shared_checked_at,
                    )
            self.pricing_errors.add(f"RegionalCatalogUnavailable:{service}:{region}:{reason}")
            self._failed_keys.add(key)
            return None
        finally:
            if raw_path is not None:
                raw_path.unlink(missing_ok=True)
            if output_path is not None:
                output_path.unlink(missing_ok=True)

    def _catalog_price(
        self,
        service_code: str,
        filters: list[dict[str, str]],
        *,
        units: tuple[str, ...],
    ) -> Optional[CatalogPrice]:
        kind_filter = next(
            (item["Value"] for item in filters if item["Field"] == _KIND_FIELD),
            None,
        )
        if kind_filter in GLOBAL_FIXED_FEE_KINDS:
            catalog = self._regional_catalog(service_code, "aws-other")
            if catalog is None:
                return None
            global_filters = [
                {"Field": "regionCode", "Value": "aws-other"}
                if item["Field"] == "regionCode"
                else item
                for item in filters
            ]
            return self._find_catalog_price(catalog, service_code, global_filters, units=units)
        region = next(
            (item["Value"] for item in filters if item["Field"] == "regionCode"),
            self.region,
        )
        catalog = self._regional_catalog(service_code, region)
        if catalog is None:
            return None
        return self._find_catalog_price(catalog, service_code, filters, units=units)

    def fargate_hourly_quote(
        self,
        cpu_units: int,
        memory_mib: int,
        architecture: str = "X86_64",
        region: Optional[str] = None,
    ) -> Optional[CatalogPrice]:
        if cpu_units <= 0 or memory_mib <= 0 or architecture.upper() not in {"X86_64", "ARM64"}:
            return None
        region = region or self.region
        catalog = self._regional_catalog("AmazonECS", region)
        if catalog is None:
            return None
        return self._fargate_catalog_quote(catalog, cpu_units, memory_mib, architecture, region)

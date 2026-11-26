"""Populate the generic AWS offer cache ahead of offline use."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError


def preload_catalog(
    catalog: OfferCatalog,
    services: list[str] | None,
    regions: list[str] | None,
    *,
    progress: Callable[[dict[str, str]], None] | None = None,
    allow_empty_regions: bool = False,
    workers: int = 1,
) -> dict[str, Any]:
    if catalog.offline:
        raise OfferCatalogError("Preloading requires network access to the AWS public indexes.")
    if type(workers) is not int or not 1 <= workers <= 8:
        raise OfferCatalogError("Catalog workers must be between 1 and 8.")
    if regions is not None and any(not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", r) for r in regions):
        raise OfferCatalogError("Invalid AWS region or price-list location code.")
    index = catalog.services(refresh=True)
    available = index["offers"]
    selected = sorted(available if services is None else set(services))
    invalid = [service for service in selected if service not in available]
    if invalid:
        raise OfferCatalogError(f"Unknown AWS offer codes: {', '.join(invalid)}.")
    results: list[dict[str, str]] = []

    def record(row: dict[str, str]) -> None:
        results.append(row)
        if progress is not None:
            progress(row)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        for service in selected:
            try:
                locations = catalog.regions(service, refresh=True)["regions"]
            except OfferCatalogError as exc:
                record({"offer_code": service, "status": "error", "error": str(exc)})
                continue
            targets = sorted(locations if regions is None else set(regions))
            if not targets:
                record({
                    "offer_code": service,
                    "status": "empty" if allow_empty_regions and regions is None else "error",
                    "error": "AWS region index is empty.",
                })

            def load_region(region: str) -> dict[str, str]:
                if region not in locations:
                    return {
                        "offer_code": service, "region": region, "status": "not_listed",
                        "error": "AWS does not list this offer in this location.",
                    }
                try:
                    version = catalog.region_version(service, region, locations[region])
                    path = catalog.root / "offers" / service / f"{region}.sqlite3"
                    try:
                        previous = catalog._cache_metadata(path, service, region)
                    except (sqlite3.Error, OSError, ValueError):
                        previous = {}
                    _, metadata = catalog.fetch(service, region, version=version)
                    return {
                        "offer_code": service, "region": region,
                        "status": "unchanged" if previous.get("version") == version else "downloaded",
                        "version": version, "publication_date": metadata["publicationDate"],
                    }
                except OfferCatalogError as exc:
                    return {
                        "offer_code": service, "region": region,
                        "status": "error", "error": str(exc),
                    }

            for row in executor.map(load_region, targets):
                record(row)
    return {
        "catalog_path": str(catalog.root),
        "service_index_publication_date": index.get("publicationDate"),
        "results": results,
        "counts": {
            status: sum(row["status"] == status for row in results)
            for status in ("downloaded", "unchanged", "not_listed", "error", "empty")
            if status != "empty" or allow_empty_regions
        },
        "warnings": catalog.warnings,
    }

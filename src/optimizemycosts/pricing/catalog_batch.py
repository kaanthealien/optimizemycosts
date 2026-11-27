"""Batch explicit catalog scenarios across services and price-list locations."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from optimizemycosts.pricing.offer_catalog import OfferCatalogError
from optimizemycosts.pricing.usage import (
    PriceCatalog, _manual_selector, estimate_catalog_selector,
)


class RegionCatalog(PriceCatalog, Protocol):
    def regions(self, service: str) -> dict[str, Any]: ...


def load_catalog_batch(path: Path) -> dict[str, Any]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate batch key: {key}.")
            result[key] = value
        return result

    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream, parse_float=Decimal, object_pairs_hook=unique_object)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"Could not read batch scenario: {exc}") from exc


def _validate_batch(data: object) -> list[dict[str, Any]]:
    if (
        not isinstance(data, dict) or set(data) != {"schema_version", "scenarios"}
        or type(data["schema_version"]) is not int or data["schema_version"] != 1
        or not isinstance(data["scenarios"], list) or not data["scenarios"]
    ):
        raise ValueError("Batch requires schema_version 1 and a non-empty scenarios array.")
    keys = {
        "id", "offer_code", "regions", "product_family", "attributes",
        "usage_type_suffix", "unit", "quantity", "tier_start", "period",
    }
    scenarios = []
    ids = set()
    for row in data["scenarios"]:
        if not isinstance(row, dict) or set(row) != keys:
            raise ValueError("Each batch scenario must contain exactly the documented fields.")
        name = row["id"]
        if not isinstance(name, str) or not name.strip() or name in ids:
            raise ValueError("Batch scenario IDs must be unique non-empty strings.")
        ids.add(name)
        regions = row["regions"]
        if regions != "all" and (
            not isinstance(regions, list) or not regions
            or any(not isinstance(region, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", region) for region in regions)
            or len(regions) != len(set(regions))
        ):
            raise ValueError(f"{name}: regions must be 'all' or a non-empty list of unique location codes.")
        selector = _manual_selector(
            {key: value for key, value in row.items() if key not in {"id", "regions"}}, name
        )
        scenarios.append({"id": name, "regions": regions, "selector": selector})
    return scenarios


def estimate_catalog_batch(catalog: RegionCatalog, data: object) -> dict[str, Any]:
    scenarios = _validate_batch(data)
    results = []
    counts = {"estimated": 0, "unresolved": 0}
    for scenario in scenarios:
        name, selector = scenario["id"], scenario["selector"]
        service = selector.offer_code
        try:
            regions = (
                sorted(catalog.regions(service)["regions"])
                if scenario["regions"] == "all" else sorted(scenario["regions"])
            )
            if not regions:
                raise OfferCatalogError(f"No locations listed for {service}.")
        except OfferCatalogError as exc:
            results.append({"id": name, "offer_code": service, "region": None,
                            "status": "unresolved", "reason": str(exc)})
            counts["unresolved"] += 1
            continue
        for region in regions:
            identity = {"id": name, "offer_code": service, "region": region}
            try:
                estimate = estimate_catalog_selector(catalog, region, selector)
            except (OfferCatalogError, ValueError) as exc:
                results.append({**identity, "status": "unresolved", "reason": str(exc)})
                counts["unresolved"] += 1
            else:
                results.append({**identity, "status": "manual-scenario", "scenario": estimate})
                counts["estimated"] += 1
    return {
        "schema_version": 1,
        "scope": "explicit-catalog-scenarios",
        "counts": counts,
        "requires_review": True,
        "results": results,
        "catalog_warnings": list(dict.fromkeys(getattr(catalog, "warnings", []))),
        "warnings": [
            "Results are independent manual scenarios, not verified Terraform resource costs or recommendations.",
            "The same supplied quantity and tier start are applied independently to every selected location; account-wide usage and shared tiers are not inferred.",
        ],
    }

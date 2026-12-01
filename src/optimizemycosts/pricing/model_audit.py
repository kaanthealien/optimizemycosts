"""Offline regional catalog compatibility checks for existing usage rules."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from optimizemycosts.pricing.audit_root_causes import classify_mismatch, location_kind
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError
from optimizemycosts.pricing.usage import (
    CatalogProductAmbiguous, CatalogProductNotFound, _tiered_price, usage_component_rules, usage_rule_resources,
)


def _diagnostics(catalog: OfferCatalog, service: str, region: str, suffix: str) -> dict[str, Any]:
    """Facts about what the catalog publishes for this location; never used to price anything."""

    def product(item: dict[str, Any]) -> dict[str, Any]:
        value = item.get("product")
        return value if isinstance(value, dict) else {}

    def usage_type(item: dict[str, Any]) -> str | None:
        attributes = product(item).get("attributes")
        return attributes.get("usagetype") if isinstance(attributes, dict) else None

    page = catalog.prices(service, region, limit=100)
    products = page.get("products", [])
    alternatives = catalog.prices(service, region, usage_suffix=suffix, limit=5).get("products", [])
    return {
        "catalog_version": page.get("version"),
        "catalog_publication_date": page.get("publication_date"),
        "location_kind": location_kind(region),
        "products_in_first_page": len(products),
        "has_more_products": page.get("next_offset") is not None,
        "product_families": sorted({str(product(item).get("productFamily")) for item in products}),
        "usage_type_samples": sorted({usage_type(item) or "" for item in products})[:25],
        "same_suffix_alternatives": [
            {
                "sku": product(item).get("sku"),
                "usage_type": usage_type(item),
                "product_family": product(item).get("productFamily"),
            }
            for item in alternatives
        ],
    }


def audit_usage_models(
    catalog: OfferCatalog, resources: list[str] | None, regions: list[str] | None,
) -> dict[str, Any]:
    if not catalog.offline:
        raise ValueError("Model audit requires an offline catalog.")
    supported = set(usage_rule_resources())
    selected = sorted(set(resources)) if resources is not None else sorted(supported)
    if not selected or not set(selected) <= supported:
        raise ValueError(f"Unknown or empty usage resource selection: {', '.join(selected)}.")
    if regions is not None and (not regions or any(not region for region in regions)):
        raise ValueError("Select at least one non-empty region.")

    region_indexes: dict[str, tuple[list[str], str | None]] = {}
    rows = []
    counts = {"compatible": 0, "incompatible": 0, "unavailable": 0}
    for resource in selected:
        architectures: tuple[str | None, ...] = ("x86_64", "arm64") if resource == "aws_lambda_function" else (None,)
        for architecture in architectures:
            rules = usage_component_rules(resource, architecture=architecture)
            for field, (service, family, attributes, suffix, units) in sorted(rules.items()):
                if regions is not None:
                    locations, index_error = sorted(set(regions)), None
                else:
                    if service not in region_indexes:
                        try:
                            locations = sorted(catalog.regions(service)["regions"])
                            region_indexes[service] = (locations, None if locations else "No regions in cached index.")
                        except OfferCatalogError as exc:
                            region_indexes[service] = ([], str(exc))
                    locations, index_error = region_indexes[service]
                for region in locations or [None]:
                    rule_data = {
                        "resource_type": resource, "usage_field": field, "architecture": architecture,
                        "offer_code": service, "product_family": family, "attributes": attributes,
                        "usage_suffix": suffix, "units": units,
                    }
                    row: dict[str, Any] = {
                        "resource_type": resource, "usage_field": field,
                        "architecture": architecture, "offer_code": service, "region": region,
                        "rule": {
                            "product_family": family, "attributes": attributes,
                            "usage_suffix": suffix, "units": units,
                        },
                        "rule_fingerprint": hashlib.sha256(
                            json.dumps(rule_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
                        ).hexdigest(),
                    }
                    try:
                        if index_error is not None:
                            raise OfferCatalogError(index_error)
                        if region is None:
                            raise OfferCatalogError("No region available for this rule.")
                        _, quote, _ = _tiered_price(
                            catalog, region, Decimal(0), service=service, product_family=family,
                            attributes=attributes, usage_suffix=suffix, units=units,
                        )
                    except OfferCatalogError as exc:
                        row.update(status="unavailable", reason=str(exc), reason_code="catalog_unavailable")
                    except CatalogProductNotFound as exc:
                        try:
                            candidates = catalog.prices(service, region, usage_suffix=suffix, limit=1)
                        except OfferCatalogError as lookup_error:
                            row.update(status="unavailable", reason=str(lookup_error), reason_code="catalog_unavailable")
                        else:
                            row.update(
                                status="incompatible", reason=str(exc),
                                reason_code="product_filters_no_match" if candidates["products"]
                                else "usage_type_no_match",
                            )
                            try:
                                row["diagnostics"] = _diagnostics(catalog, service, region, suffix)
                            except OfferCatalogError as diagnostic_error:
                                row["diagnostics"] = {"error": str(diagnostic_error)}
                            row["root_cause"] = classify_mismatch(
                                service, field, region, row["reason_code"]
                            ) or {
                                "code": "unclassified",
                                "summary": "No evidence-bound root cause has been established.",
                                "action": "Keep unknown until independent evidence is reviewed.",
                                "evidence": [],
                            }
                    except CatalogProductAmbiguous as exc:
                        row.update(status="incompatible", reason=str(exc), reason_code="ambiguous_product")
                    except ValueError as exc:
                        row.update(status="incompatible", reason=str(exc), reason_code="invalid_product_or_terms")
                    else:
                        row.update(
                            status="compatible", sku=quote["sku"], unit=quote["unit"],
                            product_family=quote["product_family"],
                            matched_attributes=quote["matched_attributes"],
                            usage_type=quote["usage_type"],
                            effective_date=quote["effective_date"],
                            catalog_publication_date=quote["catalog_publication_date"],
                            tiers=quote["tiers"],
                        )
                    counts[row["status"]] += 1
                    rows.append(row)
    root_causes: dict[str, int] = {}
    for item in rows:
        cause = item.get("root_cause")
        if cause is not None:
            root_causes[cause["code"]] = root_causes.get(cause["code"], 0) + 1
    return {
        "schema_version": 1,
        "scope": "catalog-compatibility-only",
        "offline": True,
        "counts": counts,
        "root_cause_counts": dict(sorted(root_causes.items())),
        "results": rows,
        "catalog_warnings": list(dict.fromkeys(catalog.warnings)),
        "warnings": [
            "Compatibility does not verify Terraform configuration, usage, billing, recommendations or complete costs.",
            "Rules are checked against cached catalog data; missing or stale data is not proof of AWS availability.",
            *dict.fromkeys(catalog.warnings),
        ],
    }


_AUDIT_KEYS = ("resource_type", "usage_field", "architecture", "offer_code", "region")
_AUDIT_STATUSES = ("compatible", "incompatible", "unavailable")


def _audit_tiers(value: object) -> tuple[tuple[Decimal, Decimal, Decimal], ...]:
    if not isinstance(value, list) or not value:
        raise ValueError("Compatible audit results require non-empty price tiers.")
    tiers = []
    previous = Decimal(0)
    for tier in value:
        if not isinstance(tier, dict):
            raise ValueError("Invalid audit price tier.")
        begin_raw, end_raw, rate_raw = tier.get("begin"), tier.get("end"), tier.get("unit_price_usd")
        if not all(isinstance(item, str) for item in (begin_raw, end_raw, rate_raw)):
            raise ValueError("Audit price tier values must be strings.")
        try:
            begin = Decimal(begin_raw)
            end = Decimal("Infinity") if end_raw == "Inf" else Decimal(end_raw)
            rate = Decimal(rate_raw)
            if (
                not begin.is_finite() or begin < 0 or begin != previous
                or (not end.is_finite() and end_raw != "Inf") or end <= begin
                or not rate.is_finite() or rate < 0
            ):
                raise ValueError("Invalid or non-contiguous audit price tiers.")
        except InvalidOperation as exc:
            raise ValueError("Invalid audit price tier number.") from exc
        tiers.append((begin, end, rate))
        previous = end
    if not previous.is_infinite():
        raise ValueError("Audit price tiers do not cover all usage.")
    return tuple(tiers)


def _load_audit(path: Path) -> tuple[dict[tuple[str | None, ...], dict[str, Any]], list[str]]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate audit key: {key}.")
            result[key] = value
        return result

    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream, object_pairs_hook=unique_object)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"Could not read audit {path}: {exc}") from exc
    if (
        not isinstance(data, dict) or type(data.get("schema_version")) is not int
        or data["schema_version"] != 1 or data.get("scope") != "catalog-compatibility-only"
        or data.get("offline") is not True or not isinstance(data.get("results"), list)
        or not data["results"] or not isinstance(data.get("catalog_warnings"), list)
        or any(not isinstance(warning, str) or not warning for warning in data["catalog_warnings"])
    ):
        raise ValueError(f"Invalid or unsupported model audit: {path}.")
    rows: dict[tuple[str | None, ...], dict[str, Any]] = {}
    counts = dict.fromkeys(_AUDIT_STATUSES, 0)
    for row in data["results"]:
        if not isinstance(row, dict):
            raise ValueError(f"Invalid model audit result in {path}.")
        if any(not isinstance(row.get(key), str) or not row[key] for key in ("resource_type", "usage_field", "offer_code")):
            raise ValueError(f"Invalid model audit identity in {path}.")
        if (
            "architecture" not in row or "region" not in row
            or (row["architecture"] is not None and (not isinstance(row["architecture"], str) or not row["architecture"]))
            or (row["region"] is not None and (not isinstance(row["region"], str) or not row["region"]))
            or not isinstance(row.get("rule_fingerprint"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", row["rule_fingerprint"])
        ):
            raise ValueError(f"Invalid model audit identity or rule fingerprint in {path}.")
        status = row.get("status")
        if status not in _AUDIT_STATUSES:
            raise ValueError(f"Invalid model audit status in {path}.")
        if status == "compatible":
            if row["region"] is None or any(
                not isinstance(row.get(key), str) or not row[key]
                for key in ("sku", "unit", "effective_date", "catalog_publication_date")
            ):
                raise ValueError(f"Invalid compatible model audit result in {path}.")
            _audit_tiers(row.get("tiers"))
        elif not isinstance(row.get("reason"), str) or not row["reason"]:
            raise ValueError(f"Unresolved model audit result requires a reason in {path}.")
        key = tuple(row[name] for name in _AUDIT_KEYS)
        if key in rows:
            raise ValueError(f"Duplicate model audit result in {path}.")
        rows[key] = row
        counts[status] += 1
    reported_counts = data.get("counts")
    if (
        not isinstance(reported_counts, dict) or set(reported_counts) != set(_AUDIT_STATUSES)
        or any(type(value) is not int or value < 0 for value in reported_counts.values())
        or reported_counts != counts
    ):
        raise ValueError(f"Model audit counts do not match results in {path}.")
    return rows, data["catalog_warnings"]


def compare_audit_files(baseline: Path, current: Path) -> dict[str, Any]:
    before, before_warnings = _load_audit(baseline)
    after, after_warnings = _load_audit(current)
    changes = []
    unresolved = []
    metadata_updates = []
    counts = {"unchanged": 0, "changed": 0, "added": 0, "removed": 0, "unresolved": 0, "metadata_updated": 0}
    for key in sorted(before.keys() | after.keys(), key=lambda item: tuple(value or "" for value in item)):
        old, new = before.get(key), after.get(key)
        identity = dict(zip(_AUDIT_KEYS, key))
        if (old is not None and old["status"] != "compatible") or (new is not None and new["status"] != "compatible"):
            unresolved.append({**identity, "before_status": old["status"] if old else None,
                               "after_status": new["status"] if new else None})
            counts["unresolved"] += 1
        if old is None or new is None:
            kind = "added" if old is None else "removed"
            changes.append({**identity, "change": kind, "before": old, "after": new})
            counts[kind] += 1
            continue
        fields = [name for name in ("status", "rule_fingerprint") if old[name] != new[name]]
        if old["status"] == new["status"] == "compatible":
            fields += [name for name in ("sku", "unit", "effective_date") if old[name] != new[name]]
            if "usage_type" in old and "usage_type" in new and old["usage_type"] != new["usage_type"]:
                fields.append("usage_type")
            if _audit_tiers(old["tiers"]) != _audit_tiers(new["tiers"]):
                fields.append("price_tiers")
            if old["catalog_publication_date"] != new["catalog_publication_date"]:
                metadata_updates.append({
                    **identity, "before": old["catalog_publication_date"], "after": new["catalog_publication_date"],
                })
                counts["metadata_updated"] += 1
        if fields:
            changes.append({**identity, "change": "changed", "fields": fields, "before": old, "after": new})
            counts["changed"] += 1
        elif old["status"] == new["status"] == "compatible":
            counts["unchanged"] += 1
    requires_review = bool(changes or unresolved or before_warnings or after_warnings)
    return {
        "scope": "catalog-audit-comparison",
        "counts": counts,
        "requires_review": requires_review,
        "changes": changes,
        "unresolved": unresolved,
        "metadata_updates": metadata_updates,
        "catalog_warnings": {"baseline": before_warnings, "current": after_warnings},
        "warnings": [
            "Matching audits do not prove Terraform applicability, complete costs or recommendation correctness.",
            "Rule fingerprints cover catalog filters, not Terraform guards or recommendation logic; snapshots are not authenticated.",
        ],
    }

"""Evaluate explicit component scenarios against Terraform plan changes."""

from __future__ import annotations

import re
from typing import Any

from optimizemycosts.models import Category, Finding, Severity
from optimizemycosts.pricing.declarative import (
    ComponentSpec, ResourceSpec, estimate_components, validate_resource_configuration,
)
from optimizemycosts.pricing.offer_catalog import OfferCatalogError
from optimizemycosts.pricing.usage import PriceCatalog

_REGION = re.compile(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+")


def _marked(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, dict):
        return any(_marked(item) for item in value.values())
    if isinstance(value, list):
        return any(_marked(item) for item in value)
    return True


def _blocked(mask: Any, keys: set[str]) -> bool:
    if mask is None or mask is False:
        return False
    if not isinstance(mask, dict):
        return _marked(mask)
    return any(_marked(mask.get(key)) for key in keys)


def scenario_finding(
    catalog: PriceCatalog, specs: tuple[ComponentSpec, ...], resource_type: str,
    address: str, actions: list, data: dict, file: str, assumed_region: str | None,
    resource_spec: ResourceSpec | None = None,
) -> Finding:
    keys = {"region"}
    if resource_spec is not None:
        for guard in resource_spec.guards:
            keys.add(guard["attribute"])
            if "when" in guard:
                keys.add(guard["when"]["attribute"])
    for spec in specs:
        keys.update(value["attribute"] for value in spec.filters.values() if isinstance(value, dict))
        if isinstance(spec.product_family, dict):
            keys.add(spec.product_family["attribute"])
        if isinstance(spec.usage_type_suffix, dict):
            keys.add(spec.usage_type_suffix["attribute"])
            if "prefix_attribute" in spec.usage_type_suffix:
                keys.add(spec.usage_type_suffix["prefix_attribute"])
        if "attribute" in spec.quantity:
            keys.add(spec.quantity["attribute"])

    details: dict[str, Any] = {}
    amounts: dict[str, float | None] = {}
    regions: dict[str, str | None] = {}
    for side in ("before", "after"):
        values = data.get(side)
        if values is None:
            absent = (
                side == "before" and "create" in actions and "delete" not in actions
                or side == "after" and "delete" in actions and "create" not in actions
            )
            amounts[side] = 0.0 if absent else None
            regions[side] = None
            details[side] = {"reason": "Resource absent." if absent else "Resource values are unknown."}
            continue
        if not isinstance(values, dict):
            amounts[side] = None
            regions[side] = None
            details[side] = {"reason": "Resource values are invalid."}
            continue
        if (
            _blocked(data.get(f"{side}_unknown"), keys)
            or _blocked(data.get(f"{side}_sensitive"), keys)
        ):
            amounts[side] = None
            regions[side] = None
            details[side] = {"reason": "A required value or region is unknown or sensitive."}
            continue
        region = values.get("region", assumed_region)
        if not isinstance(region, str) or not _REGION.fullmatch(region):
            amounts[side] = None
            regions[side] = None
            details[side] = {"reason": "Resource region is unresolved."}
            continue
        regions[side] = region
        try:
            if resource_spec is not None:
                validate_resource_configuration(resource_spec, values)
            amount, quote, warnings = estimate_components(catalog, region, values, 1, specs)
        except (ValueError, OfferCatalogError) as exc:
            amounts[side] = None
            details[side] = {"region": region, "reason": str(exc)}
        else:
            amounts[side] = amount
            details[side] = {"region": region, "catalog_pricing": quote, "warnings": warnings}

    return Finding(
        category=Category.COST_CHANGE,
        severity=Severity.INFO,
        title=f"User-defined catalog scenario for '{address}'",
        description=(
            "The selected components are a user-defined scenario, not a verified resource price. "
            "Applicability, shared tiers, overlap and other charges are not assessed."
        ),
        file=file,
        resource_type=resource_type,
        resource_name=address,
        region=regions["after"] or regions["before"] or assumed_region or "",
        current_monthly_cost=amounts["before"],
        optimized_monthly_cost=amounts["after"],
        recommendation="Verify the component rules and deployment requirements before using this comparison.",
        evidence=f"{address}; actions={','.join(actions)}; user-defined component scenario",
        assumptions=[
            "Only selected components are compared; account-wide tier usage is assumed to start at zero.",
            "The selected region is assumed when the plan does not specify a resource or provider region.",
        ],
        meta={
            "plan_address": address,
            "plan_actions": actions,
            "source_kind": "terraform-plan-json",
            "pricing_support": "manual-scenario",
            "scenario_pricing": details,
        },
    )

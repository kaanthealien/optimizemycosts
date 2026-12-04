"""Separate the known cost subtotal from what is unknown or unmodeled.

A subtotal covers only the priced components of priced resources. It is never
a full total while any resource is unknown, and the notice says so in every
report format.
"""

from __future__ import annotations

from typing import Any, Iterable

from optimizemycosts.models import Category, Finding

SUBTOTAL_NOTICE = (
    "Known values cover only the modeled components of priced resources. "
    "Unknown or unmodeled resources and excluded components are not included and are not zero cost. "
    "Scenario amounts are estimates, not verified resource prices."
)
OPERATING_SYSTEM_EFFECT = (
    "The AMI does not reveal the operating system. EC2 is priced as Linux; Windows, RHEL, SUSE and other "
    "licensed images cost more. Use --assume-os none to leave EC2 instances unknown."
)
GATE_NOTICE = (
    "Cost gates evaluate known increases only. Unknown resources, excluded components and manual "
    "scenarios are not evaluated, so a passing "
    "gate does not guarantee that costs stay below the threshold. The threshold is not an "
    "apply-safety check or a savings guarantee."
)


def _group_assumptions(applied: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per assumption that was applied, with how many resources it affected."""
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in applied:
        key = (item["id"], str(item["value"]), str(item["source"]))
        entry = grouped.setdefault(key, {**item, "applies_to_resources": 0})
        entry["applies_to_resources"] += 1
    return sorted(grouped.values(), key=lambda entry: (entry["id"], entry["value"]))


def _summary(
    key: str, known: float, priced: int, no_direct: int, not_created: int,
    unknown: list[str], unsupported: int, known_increase: float | None = None,
    excluded: dict[str, list[str]] | None = None,
    assumptions: list[dict[str, Any]] | None = None,
    partial: list[str] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        key: round(known, 2),
        "counts": {
            "priced": priced,
            "no_direct_charge": no_direct,
            "not_created": not_created,
            "unknown": len(unknown),
            "unsupported_resource_changes": unsupported,
        },
        "unknown_resources": sorted(unknown),
        "partial_resources": sorted(partial or []),
        "excluded_components": dict(sorted((excluded or {}).items())),
        "assumptions": _group_assumptions(assumptions or []),
        "is_complete": not unknown and not partial and unsupported == 0,
        "notice": SUBTOTAL_NOTICE,
        "gate_notice": GATE_NOTICE,
    }
    if known_increase is not None:
        result["known_monthly_increase_usd"] = round(known_increase, 2)
    return result


def static_completeness(resources: Iterable[dict]) -> dict[str, Any]:
    known = 0.0
    priced = no_direct = not_created = 0
    unknown: list[str] = []
    partial: list[str] = []
    breakdown = {"usage_based": 0, "remote_modules": 0, "unresolved": 0, "unsupported": 0}
    excluded: dict[str, list[str]] = {}
    applied: list[dict[str, Any]] = []
    for row in resources:
        status, amount = row.get("status"), row.get("monthly_usd")
        if status == "not-created":
            not_created += 1
        elif status == "no-direct-charge":
            no_direct += 1
        elif amount is None:
            unknown.append(str(row.get("address")))
            category = row.get("unknown_category")
            if category == "usage-based":
                breakdown["usage_based"] += 1
            elif category == "remote-module":
                breakdown["remote_modules"] += 1
            elif category == "unsupported":
                breakdown["unsupported"] += 1
            else:
                breakdown["unresolved"] += 1
        else:
            priced += 1
            known += amount
            if status in {"partial", "scenario", "manual-scenario"} or row.get("excluded_components"):
                partial.append(str(row.get("address")))
            if row.get("excluded_components"):
                excluded[str(row["resource_type"])] = [item["name"] for item in row["excluded_components"]]
            applied.extend(row.get("applied_assumptions") or [])
    result = _summary(
        "known_subtotal_monthly_usd", known, priced, no_direct, not_created, unknown, 0,
        excluded=excluded, assumptions=applied, partial=partial,
    )
    result["unknown_breakdown"] = breakdown
    return result


def finding_pricing_status(finding: Finding | dict) -> str | None:
    """Return priced, no-direct-charge or unknown for cost-change findings."""
    if isinstance(finding, Finding):
        category = finding.category.value
        meta, change = finding.meta, finding.estimated_monthly_change
    else:
        category = finding.get("category")
        meta, change = finding.get("meta") or {}, finding.get("estimated_monthly_change")
    if category != Category.COST_CHANGE.value:
        return None
    if isinstance(meta, dict) and meta.get("pricing_support") == "no-direct-charge":
        return "no-direct-charge"
    return "unknown" if change is None else "priced"


def plan_completeness(findings: Iterable[Finding], unsupported_changes: int = 0) -> dict[str, Any]:
    known = increase = 0.0
    priced = no_direct = 0
    unknown: list[str] = []
    partial: list[str] = []
    excluded: dict[str, list[str]] = {}
    applied: list[dict[str, Any]] = []
    for finding in findings:
        status = finding_pricing_status(finding)
        if status == "no-direct-charge":
            no_direct += 1
        elif status == "unknown":
            unknown.append(finding.resource_name or finding.title)
        elif status == "priced":
            priced += 1
            if finding.meta.get("excluded_components") or finding.meta.get("pricing_support") == "manual-scenario":
                partial.append(finding.resource_name or finding.title)
            if finding.meta.get("excluded_components"):
                excluded[finding.resource_type] = [item["name"] for item in finding.meta["excluded_components"]]
            applied.extend(finding.meta.get("applied_assumptions") or [])
            change = finding.estimated_monthly_change or 0.0
            known += change
            if change > 0 and finding.meta.get("pricing_support") != "manual-scenario":
                increase += change
    # Unsupported changes already appear as unknown findings; never count fewer than reported.
    unsupported = max(unsupported_changes, 0)
    return _summary(
        "known_monthly_change_usd", known, priced, no_direct, 0, unknown, unsupported, increase, excluded,
        applied, partial,
    )

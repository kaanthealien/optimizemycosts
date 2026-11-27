"""Discover likely AWS offer codes from Terraform resources and plans."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import hcl2
from lark.exceptions import LarkError

from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError
from optimizemycosts.scanner.terraform import _iter_resources, _scalar

_MODELED_OFFERS = {
    "aws_instance": "AmazonEC2",
    "aws_ebs_volume": "AmazonEC2",
    "aws_nat_gateway": "AmazonEC2",
    "aws_db_instance": "AmazonRDS",
    "aws_elasticache_replication_group": "AmazonElastiCache",
    "aws_ecs_service": "AmazonECS",
    "aws_ecs_task_definition": "AmazonECS",
    "aws_eip": "AmazonVPC",
    "aws_lb": "AWSELB",
    "aws_eks_cluster": "AmazonEKS",
    "aws_redshift_cluster": "AmazonRedshift",
    "aws_opensearch_domain": "AmazonES",
}

_RELATED_OFFERS = {
    "aws_s3_bucket": "AmazonS3",
    "aws_lambda_function": "AWSLambda",
    "aws_cloudwatch_log_group": "AmazonCloudWatch",
    "aws_ecr_repository": "AmazonECR",
    "aws_apigatewayv2_api": "AmazonApiGateway",
}


def _offer_candidates(resource_type: str, offers: set[str]) -> list[str]:
    tokens = resource_type.removeprefix("aws_").split("_")
    prefixes = {"".join(tokens[:index]).lower() for index in range(1, len(tokens) + 1)}
    candidates = []
    for offer in offers:
        short = re.sub(r"^(Amazon|AWS)", "", offer, flags=re.IGNORECASE).lower()
        if short and short in prefixes:
            candidates.append(offer)
    return sorted(candidates)


def _validate_mappings(catalog: OfferCatalog, mappings: dict[str, str]) -> set[str]:
    offers = set(catalog.services()["offers"])
    for resource_type, service in mappings.items():
        if not re.fullmatch(r"aws_[a-z0-9_]+", resource_type) or service not in offers:
            raise OfferCatalogError(f"Invalid resource mapping: {resource_type}={service}.")
    return offers


def _resource_mapping(resource_type: str, offers: set[str], mappings: dict[str, str]) -> tuple[str, list[str]]:
    for label, source in (("explicit", mappings), ("modeled", _MODELED_OFFERS), ("related", _RELATED_OFFERS)):
        selected = source.get(resource_type)
        if selected and selected in offers:
            return label, [selected]
    candidates = _offer_candidates(resource_type, offers)
    return ("name-candidate" if len(candidates) == 1 else "unresolved"), candidates


def _fetch_offers(catalog: OfferCatalog, resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = sorted({
        (row["offer_candidates"][0], row["region"])
        for row in resources if row["fetch_skipped_reason"] is None
    })
    fetched = []
    for service, region in keys:
        try:
            _, metadata = catalog.fetch(service, region)
            fetched.append({
                "offer_code": service,
                "region": region,
                "status": "cached",
                "publication_date": metadata["publicationDate"],
            })
        except OfferCatalogError as exc:
            fetched.append({
                "offer_code": service,
                "region": region,
                "status": "error",
                "error": str(exc),
            })
    return fetched


def inventory_root_module(
    root: Path,
    catalog: OfferCatalog,
    region: str,
    mappings: dict[str, str],
    *,
    fetch: bool,
) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", region):
        raise OfferCatalogError("Invalid AWS region or price-list location code.")
    paths = sorted(root.glob("*.tf"))
    if not paths:
        raise OfferCatalogError(f"No Terraform files found in {root}.")
    offers = _validate_mappings(catalog, mappings)
    resources = []
    warnings = []
    for path in paths:
        try:
            with path.open(encoding="utf-8") as stream:
                document = hcl2.load(stream)
        except (LarkError, OSError, UnicodeError, ValueError) as exc:
            raise OfferCatalogError(f"Could not parse {path.name}: {exc}") from exc
        if document.get("module"):
            warnings.append(f"{path.name}: module calls are not evaluated.")
        for resource_type, name, attributes in _iter_resources(document):
            if not resource_type.startswith("aws_"):
                continue
            mapping, candidates = _resource_mapping(resource_type, offers, mappings)
            reason = None
            count = _scalar(attributes.get("count", 1))
            if "provider" in attributes or "region" in attributes:
                reason = "Explicit provider or resource region is not resolved."
            elif "for_each" in attributes or type(count) is not int or count < 0:
                reason = "Resource count or for_each is not resolved."
            elif count == 0:
                reason = "Resource count is zero."
            elif len(candidates) != 1:
                reason = "Offer mapping is unknown or ambiguous."
            resources.append({
                "address": f"{resource_type}.{name}",
                "file": path.name,
                "region": region,
                "mapping": mapping,
                "offer_candidates": candidates,
                "fetch_skipped_reason": reason,
            })
    fetched = _fetch_offers(catalog, resources) if fetch else []
    return {
        "region_assumption": region,
        "resources": resources,
        "offers": fetched,
        "warnings": [
            "Name-based offer candidates are unverified and are not cost estimates.",
            "Only root-module Terraform files are scanned; provider regions and modules are not resolved.",
            *warnings,
            *catalog.warnings,
        ],
    }


def inventory_plan(
    path: Path,
    catalog: OfferCatalog,
    region: str,
    mappings: dict[str, str],
    *,
    fetch: bool,
) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", region):
        raise OfferCatalogError("Invalid AWS region or price-list location code.")
    try:
        with path.open(encoding="utf-8") as stream:
            plan = json.load(stream)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise OfferCatalogError(f"Could not read Terraform plan JSON: {exc}") from exc
    if not isinstance(plan, dict) or not isinstance(plan.get("resource_changes"), list):
        raise OfferCatalogError("Terraform plan JSON must contain a resource_changes array.")
    offers = _validate_mappings(catalog, mappings)
    resources = []
    for change in plan["resource_changes"]:
        if not isinstance(change, dict) or change.get("mode") != "managed":
            continue
        resource_type = change.get("type")
        if not isinstance(resource_type, str) or not resource_type.startswith("aws_"):
            continue
        data = change.get("change")
        if not isinstance(data, dict):
            continue
        mapping, candidates = _resource_mapping(resource_type, offers, mappings)
        before = data.get("before") if isinstance(data.get("before"), dict) else None
        after = data.get("after") if isinstance(data.get("after"), dict) else None
        unknown = data.get("after_unknown") if isinstance(data.get("after_unknown"), dict) else {}
        values = after if after is not None else before
        explicit_regions = {
            entry["region"] for entry in (before, after)
            if entry is not None and isinstance(entry.get("region"), str) and entry["region"]
        }
        selected_region = next(iter(explicit_regions)) if len(explicit_regions) == 1 else region
        reason = None
        if values is None:
            reason = "Planned resource values are unknown."
        elif after is not None and unknown.get("region") is True:
            reason = "Resource region is unknown."
        elif any(
            entry is not None and entry.get("region") is not None
            and not isinstance(entry["region"], str)
            for entry in (before, after)
        ):
            reason = "Resource region is unknown."
        elif before is not None and after is not None and bool(before.get("region")) != bool(after.get("region")):
            reason = "Resource region changes across the plan."
        elif len(explicit_regions) > 1:
            reason = "Resource region changes across the plan."
        elif not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", selected_region):
            reason = "Resource region is invalid."
        elif len(candidates) != 1:
            reason = "Offer mapping is unknown or ambiguous."
        resources.append({
            "address": str(change.get("address") or resource_type),
            "region": selected_region,
            "mapping": mapping,
            "offer_candidates": candidates,
            "fetch_skipped_reason": reason,
        })
    fetched = _fetch_offers(catalog, resources) if fetch else []
    return {
        "region_assumption": region,
        "resources": resources,
        "offers": fetched,
        "warnings": [
            "Name-based offer candidates are unverified and are not cost estimates.",
            "Provider regions are not resolved; --region is assumed unless a resource region is known.",
            *catalog.warnings,
        ],
    }

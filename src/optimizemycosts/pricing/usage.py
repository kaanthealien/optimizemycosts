"""Explicit, standalone usage scenarios from raw AWS catalog tiers."""

from __future__ import annotations

import json
import re
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Protocol


class PriceCatalog(Protocol):
    def prices(
        self, service: str, region: str, *, sku: str | None = None,
        product_family: str | None = None, attributes: dict[str, str] | None = None,
        limit: int = 20, offset: int = 0,
    ) -> dict[str, Any]: ...


_USAGE_FIELDS = {
    "aws_s3_bucket": {"standard_storage_gb_month"},
    "aws_lambda_function": {"monthly_requests", "monthly_duration_gb_seconds"},
    "aws_cloudwatch_log_group": {"standard_custom_ingested_gb", "stored_gb_month"},
    "aws_ecr_repository": {"active_storage_gb_month"},
    "aws_apigatewayv2_api": {"monthly_http_request_units"},
}
_INTEGER_FIELDS = {"monthly_requests", "monthly_http_request_units"}


def load_usage(path: Path) -> dict[str, dict[str, Decimal]]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate usage key: {key}.")
            result[key] = value
        return result

    try:
        data = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal, object_pairs_hook=unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read usage file: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Usage file must be a JSON object keyed by Terraform resource address.")
    usage = {}
    for address, entry in data.items():
        resource_type, separator, name = address.partition(".")
        if not separator or resource_type not in _USAGE_FIELDS or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError(f"Unsupported usage address: {address}.")
        allowed = _USAGE_FIELDS[resource_type]
        if not isinstance(entry, dict) or not entry or not set(entry) <= allowed:
            raise ValueError(f"{address} requires only these usage fields: {', '.join(sorted(allowed))}.")
        quantities = {}
        for field, value in entry.items():
            if type(value) not in (int, Decimal):
                raise ValueError(f"{address}: {field} must be a non-negative number.")
            amount = Decimal(value)
            if not amount.is_finite() or amount < 0 or amount > Decimal("1000000000000000"):
                raise ValueError(f"{address}: {field} must be between 0 and 1e15.")
            if field in _INTEGER_FIELDS and amount != amount.to_integral_value():
                raise ValueError(f"{address}: {field} must be an integer.")
            quantities[field] = amount
        usage[address] = quantities
    return usage


def _tiered_price(
    catalog: PriceCatalog, region: str, quantity: Decimal, *,
    service: str, product_family: str, attributes: dict[str, str],
    usage_suffix: str, units: tuple[str, ...],
) -> tuple[Decimal, dict[str, Any], list[str]]:
    result = catalog.prices(
        service, region, product_family=product_family,
        attributes={"regionCode": region, **attributes},
        limit=2,
    )
    products = result["products"]
    if len(products) != 1 or result["next_offset"] is not None:
        raise ValueError(f"Expected exactly one {service} {usage_suffix} product for {region}.")
    entry = products[0]
    if (
        not isinstance(entry, dict) or not isinstance(entry.get("product"), dict)
        or not isinstance(entry.get("terms"), dict)
    ):
        raise ValueError(f"Invalid {service} product for {region}.")
    product = entry["product"]
    attributes = product.get("attributes")
    if not isinstance(attributes, dict) or not isinstance(product.get("sku"), str):
        raise ValueError(f"Invalid {service} product attributes for {region}.")
    usage_type = attributes.get("usagetype")
    if not isinstance(usage_type, str) or not re.fullmatch(rf"(?:[A-Z0-9]+-)?{re.escape(usage_suffix)}", usage_type):
        raise ValueError(f"Unexpected {service} usage type for {region}.")
    terms = entry["terms"].get("OnDemand", {})
    if not isinstance(terms, dict) or len(terms) != 1:
        raise ValueError(f"Expected exactly one {service} On-Demand term for {region}.")
    term = next(iter(terms.values()))
    if (
        not isinstance(term, dict) or term.get("termAttributes", {})
        or not isinstance(term.get("effectiveDate"), str) or not term["effectiveDate"]
    ):
        raise ValueError(f"Unsupported {service} term for {region}.")
    tiers = []
    unit = None
    try:
        for dimension in term["priceDimensions"].values():
            dimension_unit = dimension.get("unit")
            if dimension_unit not in units or dimension.get("appliesTo", []) or (unit is not None and dimension_unit != unit):
                raise ValueError(f"Unsupported {service} price dimension.")
            unit = dimension_unit
            begin = Decimal(dimension["beginRange"])
            end = Decimal("Infinity") if dimension["endRange"] == "Inf" else Decimal(dimension["endRange"])
            rate = Decimal(dimension["pricePerUnit"]["USD"])
            if not begin.is_finite() or begin < 0 or end.is_nan() or end <= begin or not rate.is_finite() or rate < 0:
                raise ValueError(f"Invalid {service} price tier.")
            tiers.append((begin, end, rate))
    except (KeyError, TypeError, AttributeError, InvalidOperation) as exc:
        raise ValueError(f"Invalid {service} price dimensions.") from exc
    tiers.sort(key=lambda tier: tier[0])
    previous = Decimal(0)
    total = Decimal(0)
    breakdown = []
    try:
        for begin, end, rate in tiers:
            if begin != previous:
                raise ValueError(f"{service} price tiers have gaps or overlap.")
            used = max(Decimal(0), min(quantity, end) - begin)
            total += used * rate
            breakdown.append({"begin": str(begin), "end": "Inf" if end.is_infinite() else str(end),
                              "unit_price_usd": str(rate), "quantity": str(used)})
            previous = end
    except (DecimalException, OverflowError) as exc:
        raise ValueError(f"{service} price calculation exceeds supported precision.") from exc
    if not tiers or not previous.is_infinite():
        raise ValueError(f"{service} price tiers do not cover all usage.")
    return total, {
        "sku": product["sku"],
        "unit": unit,
        "quantity": float(quantity),
        "effective_date": term["effectiveDate"],
        "catalog_publication_date": result["publication_date"],
        "tiers": breakdown,
    }, result["warnings"]


def s3_standard_storage(
    catalog: PriceCatalog, region: str, quantity: Decimal
) -> tuple[float, dict[str, Any], list[str]]:
    total, quote, warnings = _tiered_price(
        catalog, region, quantity, service="AmazonS3", product_family="Storage",
        attributes={"storageClass": "General Purpose", "volumeType": "Standard", "operation": ""},
        usage_suffix="TimedStorage-ByteHrs", units=("GB-Mo",),
    )
    return _rounded(total), quote, warnings


def _rounded(total: Decimal) -> float:
    try:
        return float(total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    except (DecimalException, OverflowError) as exc:
        raise ValueError("Usage price calculation exceeds supported precision.") from exc


def estimate_usage(
    catalog: PriceCatalog, region: str, resource_type: str,
    quantities: dict[str, Decimal], *, architecture: str | None = None,
) -> tuple[float, dict[str, Any], list[str]]:
    if resource_type == "aws_s3_bucket":
        return s3_standard_storage(catalog, region, quantities["standard_storage_gb_month"])
    configs: dict[str, tuple[str, str, dict[str, str], str, tuple[str, ...]]]
    if resource_type == "aws_lambda_function":
        if architecture not in ("x86_64", "arm64"):
            raise ValueError("Lambda usage requires an explicit x86_64 or arm64 architecture.")
        arm = architecture == "arm64"
        suffix = "-ARM" if arm else ""
        configs = {
            "monthly_requests": ("AWSLambda", "Serverless", {"group": "AWS-Lambda-Requests" + suffix, "operation": ""},
                                 "Request" + suffix, ("Request", "Requests")),
            "monthly_duration_gb_seconds": ("AWSLambda", "Serverless", {"group": "AWS-Lambda-Duration" + suffix, "operation": ""},
                                            "Lambda-GB-Second" + suffix, ("Lambda-GB-Second",)),
        }
    elif resource_type == "aws_cloudwatch_log_group":
        configs = {
            "standard_custom_ingested_gb": ("AmazonCloudWatch", "Data Payload",
                {"group": "Ingested Logs", "groupDescription": "Existing system, application, and custom log files",
                 "operation": "PutLogEvents", "version": "Current"}, "DataProcessing-Bytes", ("GB",)),
            "stored_gb_month": ("AmazonCloudWatch", "Storage Snapshot",
                {"group": "Amazon CloudWatch Standard Storage pricing current", "operation": "", "version": "Current"},
                "TimedStorage-ByteHrs", ("GB-Mo",)),
        }
    elif resource_type == "aws_ecr_repository":
        configs = {"active_storage_gb_month": ("AmazonECR", "EC2 Container Registry",
                   {"storageType": "S3", "operation": ""}, "TimedStorage-ByteHrs", ("GB-Mo",))}
    elif resource_type == "aws_apigatewayv2_api":
        configs = {"monthly_http_request_units": ("AmazonApiGateway", "API Calls",
                   {"description": "HTTP API Requests", "operation": "ApiGatewayHttpApi"},
                   "ApiGatewayHttpRequest", ("Requests",))}
    else:
        raise ValueError(f"Unsupported usage resource: {resource_type}.")

    total = Decimal(0)
    components = {}
    warnings = []
    publication_dates = set()
    for field, quantity in quantities.items():
        service, family, attributes, suffix, units = configs[field]
        amount, quote, notes = _tiered_price(
            catalog, region, quantity, service=service, product_family=family,
            attributes=attributes, usage_suffix=suffix, units=units,
        )
        total += amount
        components[field] = {**quote, "unrounded_usd": str(amount)}
        publication_dates.add(quote["catalog_publication_date"])
        for note in notes:
            if note not in warnings:
                warnings.append(note)
    if len(publication_dates) != 1:
        raise ValueError(f"{resource_type}: component catalog publication dates do not match.")
    return _rounded(total), {
        "catalog_publication_date": next(iter(publication_dates)),
        "components": components,
    }, warnings

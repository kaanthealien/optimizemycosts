"""Explicit, standalone usage scenarios from raw AWS catalog tiers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Protocol


class PriceCatalog(Protocol):
    def prices(
        self, service: str, region: str, *, sku: str | None = None,
        product_family: str | None = None, attributes: dict[str, str] | None = None,
        usage_suffix: str | tuple[str, ...] | None = None,
        limit: int = 20, offset: int = 0,
    ) -> dict[str, Any]: ...


_USAGE_FIELDS = {
    "aws_s3_bucket": {"standard_storage_gb_month"},
    "aws_lambda_function": {"monthly_requests", "monthly_duration_gb_seconds"},
    "aws_cloudwatch_log_group": {"standard_custom_ingested_gb", "stored_gb_month"},
    "aws_ecr_repository": {"active_storage_gb_month"},
    "aws_apigatewayv2_api": {"monthly_http_request_units"},
    "aws_sqs_queue": {"monthly_standard_request_units", "monthly_fifo_request_units"},
    "aws_dynamodb_table": {"monthly_read_request_units", "monthly_write_request_units", "stored_gb_month"},
    "aws_sns_topic": {"monthly_fifo_publish_requests", "monthly_standard_request_units"},
    "aws_athena_workgroup": {"monthly_on_demand_sql_billable_tb", "monthly_spark_billable_dpu_hours"},
    "aws_kinesis_stream": {"monthly_standard_shard_hours", "monthly_put_payload_units"},
    "aws_secretsmanager_secret": {"secret_months", "monthly_api_calls"},
    "aws_kms_key": {"key_version_months", "monthly_billable_standard_requests"},
    "aws_nat_gateway": {"monthly_gateway_hours", "monthly_data_processed_gb"},
    "aws_lb": {"monthly_alb_hours", "monthly_alb_lcu_hours", "monthly_nlb_hours", "monthly_nlb_lcu_hours"},
    "aws_flow_log": {"monthly_cloudwatch_ingested_gb", "monthly_s3_delivered_gb"},
}
_INTEGER_FIELDS = {
    "monthly_requests", "monthly_http_request_units", "monthly_standard_request_units",
    "monthly_fifo_request_units", "monthly_read_request_units", "monthly_write_request_units",
    "monthly_fifo_publish_requests",
    "monthly_put_payload_units",
    "monthly_api_calls", "monthly_billable_standard_requests",
}


@dataclass(frozen=True)
class ManualCatalogScenario:
    offer_code: str
    sku: str
    unit: str
    quantity: Decimal
    tier_start: Decimal


@dataclass(frozen=True)
class ManualCatalogScenarios:
    components: tuple[ManualCatalogScenario, ...]


@dataclass(frozen=True)
class ManualCatalogSelector:
    offer_code: str
    product_family: str | None
    attributes: dict[str, str]
    usage_type_suffix: str
    unit: str
    quantity: Decimal
    tier_start: Decimal


@dataclass(frozen=True)
class ManualCatalogSelectors:
    components: tuple[ManualCatalogSelector, ...]


UsageSpec = (
    dict[str, Decimal] | ManualCatalogScenario | ManualCatalogScenarios
    | ManualCatalogSelector | ManualCatalogSelectors
)


def _usage_number(value: object, label: str) -> Decimal:
    if type(value) not in (int, Decimal):
        raise ValueError(f"{label} must be a non-negative number.")
    amount = Decimal(value)
    if not amount.is_finite() or amount < 0 or amount > Decimal("1000000000000000"):
        raise ValueError(f"{label} must be between 0 and 1e15.")
    return amount


def _manual_scenario(value: object, label: str) -> ManualCatalogScenario:
    if not isinstance(value, dict) or set(value) != {"offer_code", "sku", "unit", "quantity", "tier_start", "period"}:
        raise ValueError(f"{label}: catalog_scenario requires offer_code, sku, unit, quantity, tier_start and period.")
    if any(not isinstance(value[key], str) or not value[key].strip() for key in ("offer_code", "sku", "unit")):
        raise ValueError(f"{label}: offer_code, sku and unit must be non-empty strings.")
    if value["period"] != "month":
        raise ValueError(f"{label}: catalog_scenario period must be month.")
    return ManualCatalogScenario(
        offer_code=value["offer_code"], sku=value["sku"], unit=value["unit"],
        quantity=_usage_number(value["quantity"], f"{label}: quantity"),
        tier_start=_usage_number(value["tier_start"], f"{label}: tier_start"),
    )


def _manual_selector(value: object, label: str) -> ManualCatalogSelector:
    keys = {
        "offer_code", "product_family", "attributes", "usage_type_suffix",
        "unit", "quantity", "tier_start", "period",
    }
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError(f"{label}: catalog selector requires exactly the documented fields.")
    service, family, attributes = value["offer_code"], value["product_family"], value["attributes"]
    if not isinstance(service, str) or not re.fullmatch(r"[A-Za-z0-9]{1,128}", service):
        raise ValueError(f"{label}: invalid AWS offer code.")
    if family is not None and (not isinstance(family, str) or not family.strip()):
        raise ValueError(f"{label}: product_family must be a non-empty string or null.")
    if (
        not isinstance(attributes, dict)
        or any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,127}", key)
               or key == "regionCode" or not isinstance(item, str)
               for key, item in attributes.items())
        or (not attributes and family is None)
    ):
        raise ValueError(f"{label}: provide a product family or exact attributes; regionCode is automatic.")
    if any(not isinstance(value[key], str) or not value[key].strip() for key in ("usage_type_suffix", "unit")):
        raise ValueError(f"{label}: usage_type_suffix and unit must be non-empty strings.")
    if len(value["usage_type_suffix"]) > 512:
        raise ValueError(f"{label}: usage_type_suffix is too long.")
    if value["period"] != "month":
        raise ValueError(f"{label}: period must be month.")
    return ManualCatalogSelector(
        service, family, attributes, value["usage_type_suffix"], value["unit"],
        _usage_number(value["quantity"], f"{label}: quantity"),
        _usage_number(value["tier_start"], f"{label}: tier_start"),
    )


def load_usage(path: Path) -> dict[str, UsageSpec]:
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
    usage: dict[str, UsageSpec] = {}
    for address, entry in data.items():
        index = r'(?:\[(?:[0-9]+|"(?:[^"\\]|\\.)*")\])?'
        match = re.fullmatch(
            rf'(?:[^:]+::)?(?:module\.[A-Za-z0-9_-]+{index}\.)*'
            rf'(aws_[a-z0-9_]+)\.[A-Za-z0-9_-]+{index}', address,
        )
        if match is None:
            raise ValueError(f"Unsupported usage address: {address}.")
        resource_type = match.group(1)
        if isinstance(entry, dict) and set(entry) == {"catalog_scenario"}:
            usage[address] = _manual_scenario(entry["catalog_scenario"], address)
            continue
        if isinstance(entry, dict) and set(entry) == {"catalog_scenarios"}:
            components = entry["catalog_scenarios"]
            if not isinstance(components, list) or not components:
                raise ValueError(f"{address}: catalog_scenarios must be a non-empty list.")
            usage[address] = ManualCatalogScenarios(tuple(
                _manual_scenario(component, f"{address}: component {index}")
                for index, component in enumerate(components, start=1)
            ))
            continue
        if isinstance(entry, dict) and set(entry) == {"catalog_selector"}:
            usage[address] = _manual_selector(entry["catalog_selector"], address)
            continue
        if isinstance(entry, dict) and set(entry) == {"catalog_selectors"}:
            components = entry["catalog_selectors"]
            if not isinstance(components, list) or not components:
                raise ValueError(f"{address}: catalog_selectors must be a non-empty list.")
            usage[address] = ManualCatalogSelectors(tuple(
                _manual_selector(component, f"{address}: component {index}")
                for index, component in enumerate(components, start=1)
            ))
            continue
        if resource_type not in _USAGE_FIELDS:
            raise ValueError(f"Unsupported usage address: {address}; select an explicit catalog scenario or selector.")
        allowed = _USAGE_FIELDS[resource_type]
        if not isinstance(entry, dict) or not entry or not set(entry) <= allowed:
            raise ValueError(f"{address} requires only these usage fields: {', '.join(sorted(allowed))}.")
        quantities = {}
        for field, value in entry.items():
            amount = _usage_number(value, f"{address}: {field}")
            if field in _INTEGER_FIELDS and amount != amount.to_integral_value():
                raise ValueError(f"{address}: {field} must be an integer.")
            quantities[field] = amount
        usage[address] = quantities
    return usage


def _usage_type_pattern(region: str, suffix: str) -> re.Pattern[str]:
    return re.compile(rf"(?:(?:[A-Z0-9]+|{re.escape(region)})-)?{re.escape(suffix)}")


class CatalogProductNotFound(ValueError):
    """No product matched the configured catalog filters."""


class CatalogProductAmbiguous(ValueError):
    """More than one product matched the configured catalog filters."""


def _tiered_price(
    catalog: PriceCatalog, region: str, quantity: Decimal, *,
    service: str, product_family: str | None, attributes: dict[str, str],
    usage_suffix: str | tuple[str, ...], units: tuple[str, ...],
) -> tuple[Decimal, dict[str, Any], list[str]]:
    result = catalog.prices(
        service, region, product_family=product_family,
        attributes={"regionCode": region, **attributes},
        usage_suffix=usage_suffix, limit=2,
    )
    products = result["products"]
    if not products and result["next_offset"] is None:
        raise CatalogProductNotFound(f"Expected exactly one {service} {usage_suffix} product for {region}.")
    if len(products) != 1 or result["next_offset"] is not None:
        raise CatalogProductAmbiguous(f"Expected exactly one {service} {usage_suffix} product for {region}.")
    entry = products[0]
    if (
        not isinstance(entry, dict) or not isinstance(entry.get("product"), dict)
        or not isinstance(entry.get("terms"), dict)
    ):
        raise ValueError(f"Invalid {service} product for {region}.")
    product = entry["product"]
    product_attributes = product.get("attributes")
    if not isinstance(product_attributes, dict) or not isinstance(product.get("sku"), str):
        raise ValueError(f"Invalid {service} product attributes for {region}.")
    if (
        product_attributes.get("regionCode") != region
        or (product_family is not None and product.get("productFamily") != product_family)
        or any(product_attributes.get(key) != value for key, value in attributes.items())
    ):
        raise ValueError(f"{service} product does not match the requested region or attributes.")
    usage_type = product_attributes.get("usagetype")
    suffixes = (usage_suffix,) if isinstance(usage_suffix, str) else usage_suffix
    if not isinstance(usage_type, str) or not any(
        _usage_type_pattern(region, suffix).fullmatch(usage_type) for suffix in suffixes
    ):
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
    total, unit, breakdown = _calculate_tiers(term, quantity, Decimal(0), units, service)
    return total, {
        "sku": product["sku"],
        "product_family": product.get("productFamily"),
        "matched_attributes": {"regionCode": region, **attributes},
        "usage_type": usage_type,
        "unit": unit,
        "quantity": float(quantity),
        "effective_date": term["effectiveDate"],
        "catalog_publication_date": result["publication_date"],
        "tiers": breakdown,
    }, result["warnings"]


def _calculate_tiers(
    term: dict[str, Any], quantity: Decimal, tier_start: Decimal,
    units: tuple[str, ...], service: str,
) -> tuple[Decimal, str, list[dict[str, str]]]:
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
            used = max(Decimal(0), min(tier_start + quantity, end) - max(tier_start, begin))
            total += used * rate
            breakdown.append({"begin": str(begin), "end": "Inf" if end.is_infinite() else str(end),
                              "unit_price_usd": str(rate), "quantity": str(used)})
            previous = end
    except (DecimalException, OverflowError) as exc:
        raise ValueError(f"{service} price calculation exceeds supported precision.") from exc
    if not tiers or not previous.is_infinite():
        raise ValueError(f"{service} price tiers do not cover all usage.")
    if not isinstance(unit, str):
        raise ValueError(f"{service} price unit is invalid.")
    return total, unit, breakdown


def estimate_catalog_scenario(
    catalog: PriceCatalog, service: str, region: str, sku: str,
    quantity: Decimal, unit: str, tier_start: Decimal,
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9]{1,128}", sku):
        raise ValueError("SKU must be an AWS product SKU.")
    for label, value in (("quantity", quantity), ("tier start", tier_start)):
        if not value.is_finite() or value < 0 or value > Decimal("1000000000000000"):
            raise ValueError(f"{label} must be between 0 and 1e15.")
    if not unit:
        raise ValueError("An exact AWS price unit is required.")
    result = catalog.prices(service, region, sku=sku, limit=2)
    products = result["products"]
    if len(products) != 1 or result["next_offset"] is not None:
        raise ValueError(f"SKU {sku} was not found uniquely in {service}/{region}.")
    entry = products[0]
    if not isinstance(entry, dict) or not isinstance(entry.get("product"), dict) or not isinstance(entry.get("terms"), dict):
        raise ValueError("Invalid catalog product.")
    product = entry["product"]
    attributes = product.get("attributes")
    if product.get("sku") != sku or not isinstance(attributes, dict) or attributes.get("regionCode") != region:
        raise ValueError("Product SKU or region does not match the requested scenario.")
    terms = entry["terms"].get("OnDemand", {})
    if not isinstance(terms, dict) or len(terms) != 1:
        raise ValueError("Scenario requires exactly one On-Demand term.")
    term = next(iter(terms.values()))
    if (
        not isinstance(term, dict) or term.get("termAttributes", {})
        or not isinstance(term.get("effectiveDate"), str) or not term["effectiveDate"]
    ):
        raise ValueError("Unsupported On-Demand term.")
    total, _, tiers = _calculate_tiers(term, quantity, tier_start, (unit,), service)
    return {
        "status": "manual-scenario",
        "offer_code": service,
        "region": region,
        "sku": sku,
        "product": product,
        "unit": unit,
        "quantity": str(quantity),
        "tier_start": str(tier_start),
        "component_usd": str(total),
        "component_usd_rounded": _rounded(total),
        "effective_date": term["effectiveDate"],
        "catalog_publication_date": result["publication_date"],
        "tiers": tiers,
        "warnings": [
            "Manual SKU scenario; Terraform applicability, billing period and account-wide usage are not verified.",
            "Only the selected On-Demand price dimensions are included; other charges and discounts are excluded.",
            "Catalog tiers can include free allowances; tier start must reflect the applicable shared usage.",
            *result["warnings"],
        ],
    }


def estimate_catalog_selector(
    catalog: PriceCatalog, region: str, selector: ManualCatalogSelector,
) -> dict[str, Any]:
    _, quote, selection_warnings = _tiered_price(
        catalog, region, Decimal(0), service=selector.offer_code,
        product_family=selector.product_family, attributes=selector.attributes,
        usage_suffix=selector.usage_type_suffix, units=(selector.unit,),
    )
    estimate = estimate_catalog_scenario(
        catalog, selector.offer_code, region, quote["sku"], selector.quantity,
        selector.unit, selector.tier_start,
    )
    product = estimate["product"]
    attributes = product["attributes"]
    if (
        (selector.product_family is not None and product.get("productFamily") != selector.product_family)
        or any(attributes.get(key) != value for key, value in selector.attributes.items())
        or not isinstance(attributes.get("usagetype"), str)
        or not _usage_type_pattern(region, selector.usage_type_suffix).fullmatch(attributes["usagetype"])
    ):
        raise ValueError("Selected product changed or does not match the scenario filters.")
    estimate["period"] = "month"
    estimate["warnings"] = list(dict.fromkeys([*estimate["warnings"], *selection_warnings]))
    return estimate


def estimate_catalog_scenarios(
    catalog: PriceCatalog, region: str,
    scenarios: ManualCatalogScenarios | ManualCatalogSelectors,
) -> dict[str, Any]:
    if not scenarios.components:
        raise ValueError("At least one catalog scenario component is required.")
    components = []
    warnings = [
        "Manual components may overlap; applicability, shared tiers and completeness are not verified."
    ]
    total = Decimal(0)
    publication_dates = set()
    for index, scenario in enumerate(scenarios.components, start=1):
        try:
            component = (
                estimate_catalog_selector(catalog, region, scenario)
                if isinstance(scenario, ManualCatalogSelector)
                else estimate_catalog_scenario(
                    catalog, scenario.offer_code, region, scenario.sku,
                    scenario.quantity, scenario.unit, scenario.tier_start,
                )
            )
        except ValueError as exc:
            raise ValueError(f"Catalog scenario component {index}: {exc}") from exc
        component["period"] = "month"
        total += Decimal(component["component_usd"])
        publication_dates.add(component["catalog_publication_date"])
        components.append(component)
        for warning in component["warnings"]:
            if warning not in warnings:
                warnings.append(warning)
    if len(publication_dates) > 1:
        warnings.append("Components use different catalog publication dates; see each component.")
    return {
        "status": "manual-scenario",
        "region": region,
        "period": "month",
        "components": components,
        "component_usd": str(total),
        "component_usd_rounded": _rounded(total),
        "catalog_publication_date": next(iter(publication_dates)) if len(publication_dates) == 1 else None,
        "warnings": warnings,
    }


def s3_standard_storage(
    catalog: PriceCatalog, region: str, quantity: Decimal
) -> tuple[float, dict[str, Any], list[str]]:
    service, family, attributes, suffix, units = usage_component_rules("aws_s3_bucket")["standard_storage_gb_month"]
    total, quote, warnings = _tiered_price(
        catalog, region, quantity, service=service, product_family=family,
        attributes=attributes, usage_suffix=suffix, units=units,
    )
    return _rounded(total), quote, warnings


def _rounded(total: Decimal) -> float:
    try:
        return float(total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    except (DecimalException, OverflowError) as exc:
        raise ValueError("Usage price calculation exceeds supported precision.") from exc


def usage_component_rules(
    resource_type: str, *, architecture: str | None = None,
) -> dict[str, tuple[str, str | None, dict[str, str], str | tuple[str, ...], tuple[str, ...]]]:
    configs: dict[str, tuple[str, str | None, dict[str, str], str | tuple[str, ...], tuple[str, ...]]]
    if resource_type == "aws_s3_bucket":
        configs = {
            "standard_storage_gb_month": ("AmazonS3", "Storage",
                {"storageClass": "General Purpose", "volumeType": "Standard", "operation": ""},
                "TimedStorage-ByteHrs", ("GB-Mo",)),
        }
    elif resource_type == "aws_lambda_function":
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
    elif resource_type == "aws_sqs_queue":
        configs = {
            "monthly_standard_request_units": ("AWSQueueService", "API Request",
                {"group": "SQS-APIRequest-Tier1", "queueType": "Standard", "operation": ""},
                ("Requests-Tier1", "Requests-RBP"), ("Requests",)),
            "monthly_fifo_request_units": ("AWSQueueService", "API Request",
                {"group": "SQS-APIRequest-Tier1", "queueType": "FIFO (first-in, first-out)", "operation": ""},
                ("Requests-FIFO-Tier1", "Requests-FIFO-RBP"), ("Requests",)),
        }
    elif resource_type == "aws_dynamodb_table":
        configs = {
            "monthly_read_request_units": ("AmazonDynamoDB", "Amazon DynamoDB PayPerRequest Throughput",
                {"group": "DDB-ReadUnits", "operation": "PayPerRequestThroughput"},
                "ReadRequestUnits", ("ReadRequestUnits",)),
            "monthly_write_request_units": ("AmazonDynamoDB", "Amazon DynamoDB PayPerRequest Throughput",
                {"group": "DDB-WriteUnits", "operation": "PayPerRequestThroughput"},
                "WriteRequestUnits", ("WriteRequestUnits",)),
            "stored_gb_month": ("AmazonDynamoDB", "Database Storage",
                {"volumeType": "Amazon DynamoDB - Indexed DataStore", "operation": ""},
                "TimedStorage-ByteHrs", ("GB-Mo",)),
        }
    elif resource_type == "aws_sns_topic":
        configs = {
            "monthly_fifo_publish_requests": ("AmazonSNS", None,
                {"group": "SNS-FIFO-Requests", "operation": ""}, "F-Request-Tier1", ("Requests",)),
            "monthly_standard_request_units": ("AmazonSNS", "API Request",
                {"group": "SNS-Requests-Tier1", "operation": ""}, "Requests-Tier1", ("Requests",)),
        }
    elif resource_type == "aws_athena_workgroup":
        configs = {
            "monthly_on_demand_sql_billable_tb": ("AmazonAthena", "Athena Queries",
                {"description": "Charged for total data scanned per query with a minimum 10MB for each successful or cancelled queries",
                 "operation": ""}, "DataScannedInTB", ("Terabytes",)),
            "monthly_spark_billable_dpu_hours": ("AmazonAthena", "Athena Spark",
                {"operation": "Spark_Execution", "nodeType": "NA", "nodeSize": "1"},
                "CodeExecutionInDPUHours", ("DPU-Hour",)),
        }
    elif resource_type == "aws_kinesis_stream":
        configs = {
            "monthly_standard_shard_hours": ("AmazonKinesis", "Kinesis Streams",
                {"group": "Provisioned shard hour", "operation": "shardHourStorage"},
                "Storage-ShardHour", ("ShardHour",)),
            "monthly_put_payload_units": ("AmazonKinesis", "Kinesis Streams",
                {"group": "Payload Units", "operation": "PutRequest"},
                "PutRequestPayloadUnits", ("PutRequest",)),
        }
    elif resource_type == "aws_secretsmanager_secret":
        configs = {
            "secret_months": ("AWSSecretsManager", "Secret",
                {"group": "AWSSecretsManager-Secret", "operation": ""},
                ("AWSSecretsManager-Secrets", "AWSSecretsManager-Secret"), ("Secrets",)),
            "monthly_api_calls": ("AWSSecretsManager", "API Request",
                {"group": "AWSSecretsManager-APIRequest", "operation": ""},
                ("AWSSecretsManagerAPIRequest", "AWSSecretsManager-APIRequests"), ("API Requests",)),
        }
    elif resource_type == "aws_kms_key":
        configs = {
            "key_version_months": ("awskms", "Encryption Key",
                {"operation": ""}, "KMS-Keys", ("Keys",)),
            "monthly_billable_standard_requests": ("awskms", "API Request",
                {"group": "awskms-APIRequest-All", "operation": ""},
                "KMS-Requests", ("Requests",)),
        }
    elif resource_type == "aws_nat_gateway":
        configs = {
            "monthly_gateway_hours": ("AmazonEC2", "NAT Gateway",
                {"operation": "NatGateway", "locationType": "AWS Region"},
                "NatGateway-Hours", ("Hrs",)),
            "monthly_data_processed_gb": ("AmazonEC2", "NAT Gateway",
                {"operation": "NatGateway", "locationType": "AWS Region"},
                "NatGateway-Bytes", ("GB",)),
        }
    elif resource_type == "aws_lb":
        configs = {
            "monthly_alb_hours": ("AWSELB", "Load Balancer-Application",
                {"locationType": "AWS Region", "operation": "LoadBalancing:Application"},
                "LoadBalancerUsage", ("Hrs",)),
            "monthly_alb_lcu_hours": ("AWSELB", "Load Balancer-Application",
                {"locationType": "AWS Region", "operation": "LoadBalancing:Application"},
                "LCUUsage", ("LCU-Hrs",)),
            "monthly_nlb_hours": ("AWSELB", "Load Balancer-Network",
                {"locationType": "AWS Region", "operation": "LoadBalancing:Network"},
                "LoadBalancerUsage", ("Hrs",)),
            "monthly_nlb_lcu_hours": ("AWSELB", "Load Balancer-Network",
                {"locationType": "AWS Region", "operation": "LoadBalancing:Network"},
                "LCUUsage", ("LCU-Hrs",)),
        }
    elif resource_type == "aws_flow_log":
        configs = {
            "monthly_cloudwatch_ingested_gb": ("AmazonCloudWatch", "Data Payload",
                {"operation": "PutLogEvents", "group": "Ingested Logs"},
                "VendedLog-Bytes", ("GB",)),
            "monthly_s3_delivered_gb": ("AmazonCloudWatch", "Data Payload",
                {"operation": "", "group": "Delivered Logs"},
                "S3-Egress-Bytes", ("GB",)),
        }
    else:
        raise ValueError(f"Unsupported usage resource: {resource_type}.")
    if set(configs) != _USAGE_FIELDS[resource_type]:
        raise ValueError(f"Usage fields and component rules disagree for {resource_type}.")
    return configs


def usage_rule_resources() -> tuple[str, ...]:
    return tuple(sorted(_USAGE_FIELDS))


def estimate_usage(
    catalog: PriceCatalog, region: str, resource_type: str,
    quantities: dict[str, Decimal], *, architecture: str | None = None,
) -> tuple[float, dict[str, Any], list[str]]:
    configs = usage_component_rules(resource_type, architecture=architecture)
    if resource_type == "aws_s3_bucket":
        return s3_standard_storage(catalog, region, quantities["standard_storage_gb_month"])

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

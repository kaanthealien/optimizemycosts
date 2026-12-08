#!/usr/bin/env python3
"""Build a compact catalog from downloaded AWS regional offer files."""

from __future__ import annotations

import argparse
import gzip
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


ATTRIBUTES_BY_KIND = {
    "ec2_instance": (
        "instanceType",
        "regionCode",
        "operatingSystem",
        "tenancy",
        "capacitystatus",
        "preInstalledSw",
        "operation",
    ),
    "rds_instance": (
        "instanceType",
        "regionCode",
        "databaseEngine",
        "deploymentOption",
    ),
    "aurora_instance": ("instanceType", "regionCode", "databaseEngine", "deploymentOption"),
    "aurora_instance_io_optimized": ("instanceType", "regionCode", "databaseEngine", "deploymentOption"),
    "elasticache_instance": ("instanceType", "regionCode", "cacheEngine"),
    "fargate_x86_vcpu": ("regionCode",),
    "fargate_x86_memory": ("regionCode",),
    "fargate_arm_vcpu": ("regionCode", "cpuArchitecture"),
    "fargate_arm_memory": ("regionCode", "cpuArchitecture"),
    "ebs_storage": ("regionCode", "volumeApiName"),
    "nat_gateway": ("regionCode", "usagetype"),
    "public_ipv4": ("regionCode", "group", "usagetype"),
    "alb_hourly": ("regionCode",),
    "nlb_hourly": ("regionCode",),
    "eks_standard_cluster": ("regionCode",),
    "redshift_node": ("regionCode", "instanceType", "locationType", "operation"),
    "opensearch_node": ("regionCode", "instanceType", "locationType", "operation"),
    "mq_broker": ("regionCode", "instanceType", "brokerEngine", "deploymentOption", "locationType", "operation"),
    "kms_key": ("regionCode", "usagetype"),
    "secretsmanager_secret": ("regionCode", "usagetype"),
    "cloudwatch_alarm_standard": ("regionCode", "usagetype"),
    "cloudwatch_alarm_high_resolution": ("regionCode", "usagetype"),
    "cloudwatch_alarm_composite": ("regionCode", "usagetype"),
    "cloudwatch_dashboard": ("regionCode", "usagetype"),
    "route53_hosted_zone": ("regionCode", "usagetype"),
    "route53_health_check_aws": ("regionCode", "usagetype"),
    "route53_profile": ("regionCode", "usagetype"),
    "wafv2_web_acl": ("regionCode", "usagetype", "group"),
    "wafv2_web_acl_global": ("regionCode", "usagetype", "group"),
    "dynamodb_provisioned_rcu": ("regionCode", "usagetype", "operation", "group"),
    "dynamodb_provisioned_wcu": ("regionCode", "usagetype", "operation", "group"),
    "ebs_gp3_iops": ("regionCode", "usagetype"),
    "ebs_gp3_throughput": ("regionCode", "usagetype"),
    "vpc_interface_endpoint": ("regionCode", "usagetype", "endpointType"),
    "vpn_connection": ("regionCode", "usagetype", "operation"),
    "transit_gateway_vpc_attachment": ("regionCode", "usagetype", "group", "operation"),
}
# Fixed monthly or hourly fees selected by exactly one usage type each. The region prefix of KMS
# usage types is the full region code ("eu-central-1-KMS-Keys"); the others use the short code.
FIXED_FEE_PRODUCTS: dict[str, tuple[str, str | None, str, str]] = {
    # kind: (service code, product family, usage type pattern after the region prefix, unit)
    "kms_key": ("awskms", "Encryption Key", r"KMS-Keys", "Keys"),
    "secretsmanager_secret": ("AWSSecretsManager", "Secret", r"AWSSecretsManager-Secrets?", "Secrets"),
    "cloudwatch_alarm_standard": ("AmazonCloudWatch", "Alarm", r"CW:AlarmMonitorUsage", "Alarms"),
    "cloudwatch_alarm_high_resolution": ("AmazonCloudWatch", "Alarm", r"CW:HighResAlarmMonitorUsage", "Alarms"),
    "cloudwatch_alarm_composite": ("AmazonCloudWatch", "Alarm", r"CW:CompositeAlarmMonitorUsage", "Alarms"),
    "cloudwatch_dashboard": ("AmazonCloudWatch", "Dashboard", r"DashboardsUsageHour-Basic", "Dashboards"),
    "route53_hosted_zone": ("AmazonRoute53", "DNS Zone", r"HostedZone", "HostedZone"),
    "route53_health_check_aws": ("AmazonRoute53", "DNS Health Check", r"Health-Check-AWS", "Mo"),
    "route53_profile": ("AmazonRoute53", "DNS Query", r"DNS-ProfileBasePackage", "Hrs"),
    "wafv2_web_acl": ("awswaf", "Web Application Firewall", r"WebACLV2", "Month"),
    "wafv2_web_acl_global": ("awswaf", "Web Application Firewall", r"Global-WebACLV2", "Month"),
    "dynamodb_provisioned_rcu": ("AmazonDynamoDB", "Provisioned IOPS", r"ReadCapacityUnit-Hrs", "ReadCapacityUnit-Hrs"),
    "dynamodb_provisioned_wcu": ("AmazonDynamoDB", "Provisioned IOPS", r"WriteCapacityUnit-Hrs", "WriteCapacityUnit-Hrs"),
    "ebs_gp3_iops": ("AmazonEC2", "System Operation", r"EBS:VolumeP-IOPS\.gp3", "IOPS-Mo"),
    "ebs_gp3_throughput": ("AmazonEC2", "Provisioned Throughput", r"EBS:VolumeP-Throughput\.gp3", "GiBps-mo"),
    "vpc_interface_endpoint": ("AmazonVPC", "VpcEndpoint", r"VpcEndpoint-Hours", "Hrs"),
    "vpn_connection": ("AmazonVPC", "Cloud Connectivity", r"VPN-Usage-Hours:ipsec\.1", "Hrs"),
    "transit_gateway_vpc_attachment": ("AmazonVPC", None, r"TransitGateway-Hours", "hour"),
}
# Global fixed-fee products carry location="Any" and no regionCode in the AWS offer file.
GLOBAL_FIXED_FEE_KINDS = frozenset({
    "route53_hosted_zone",
    "cloudwatch_dashboard",
    "route53_health_check_aws",
    "wafv2_web_acl_global",
})
# Base-tier beginRange/endRange overrides where the AWS catalog uses a volume-discount or free-tier split.
FIXED_FEE_BEGIN_RANGES: dict[str, str] = {
    "route53_health_check_aws": "50",
    "dynamodb_provisioned_rcu": "18600",
    "dynamodb_provisioned_wcu": "18600",
}
FIXED_FEE_END_RANGES: dict[str, str] = {"route53_hosted_zone": "25"}
FIXED_FEE_ATTRIBUTES: dict[str, dict[str, str]] = {
    "vpc_interface_endpoint": {"endpointType": "PrivateLink", "operation": "VpcEndpoint"},
    "vpn_connection": {"operation": "CreateVpnConnection"},
    "transit_gateway_vpc_attachment": {
        "group": "AWSTransitGateway",
        "operation": "TransitGatewayVPC",
    },
    "wafv2_web_acl": {"group": "Web ACL"},
    "wafv2_web_acl_global": {"group": "Web ACL"},
    "dynamodb_provisioned_rcu": {"operation": "CommittedThroughput", "group": "DDB-ReadUnits"},
    "dynamodb_provisioned_wcu": {"operation": "CommittedThroughput", "group": "DDB-WriteUnits"},
}
REQUIRED_CATALOG_KINDS = frozenset(
    {
        "ec2_instance",
        "rds_instance",
        "aurora_instance",
        "aurora_instance_io_optimized",
        "elasticache_instance",
        "fargate_x86_vcpu",
        "fargate_x86_memory",
        "fargate_arm_vcpu",
        "fargate_arm_memory",
        "ebs_storage",
        "nat_gateway",
        "public_ipv4",
        "alb_hourly",
        "nlb_hourly",
        "eks_standard_cluster",
        "redshift_node",
        "opensearch_node",
        "mq_broker",
        *FIXED_FEE_PRODUCTS,
    }
)


def _read_publication_date(index_path: Path) -> str | None:
    import ijson

    with index_path.open("rb") as stream:
        return next(ijson.items(stream, "publicationDate"), None)


def _product_kind(product: dict[str, Any], region: str) -> str | None:
    attributes = product.get("attributes", {})
    family = product.get("productFamily")
    instance_type = attributes.get("instanceType")
    for kind, (service_code, product_family, usage_pattern, _unit) in FIXED_FEE_PRODUCTS.items():
        if kind in GLOBAL_FIXED_FEE_KINDS:
            if attributes.get("location") != "Any":
                continue
        elif attributes.get("regionCode") != region:
            continue
        if (
            family == product_family
            and attributes.get("servicecode") == service_code
            and re.fullmatch(rf"(?:[A-Z0-9]+-|{re.escape(region)}-)?{usage_pattern}", str(attributes.get("usagetype", "")))
            and all(attributes.get(key) == value for key, value in FIXED_FEE_ATTRIBUTES.get(kind, {}).items())
        ):
            return kind
    if attributes.get("regionCode") != region:
        return None
    if (
        family == "Broker Instances"
        and attributes.get("servicecode") == "AmazonMQ"
        and attributes.get("locationType") == "AWS Region"
        and attributes.get("operation") == "CreateBroker:0001"
        and attributes.get("brokerEngine") in {"ActiveMQ", "RabbitMQ"}
        and attributes.get("deploymentOption") in {"Single-AZ", "Multi-AZ"}
        and isinstance(instance_type, str)
    ):
        return "mq_broker"
    if (
        family == "Amazon OpenSearch Service Instance"
        and attributes.get("servicecode") == "AmazonES"
        and attributes.get("locationType") == "AWS Region"
        and attributes.get("operation") == "ESDomain"
        and isinstance(instance_type, str)
        and re.fullmatch(r"[a-z0-9]+\.[a-z0-9]+\.search", instance_type)
        and re.fullmatch(
            rf"(?:[A-Z0-9]+-)?ESInstance:{re.escape(instance_type.removesuffix('.search'))}",
            str(attributes.get("usagetype", "")),
        )
    ):
        return "opensearch_node"
    if (
        family == "Compute Instance"
        and attributes.get("servicecode") == "AmazonRedshift"
        and attributes.get("locationType") == "AWS Region"
        and attributes.get("operation") == "RunComputeNode:0001"
        and isinstance(instance_type, str)
        and re.fullmatch(
            rf"(?:[A-Z0-9]+-)?Node:{re.escape(instance_type)}",
            str(attributes.get("usagetype", "")),
        )
    ):
        return "redshift_node"
    if (
        family == "Compute"
        and attributes.get("servicecode") == "AmazonEKS"
        and attributes.get("locationType") == "AWS Region"
        and attributes.get("operation") == "CreateOperation"
        and attributes.get("tiertype") == "HAStandard"
        and re.fullmatch(
            r"(?:[A-Z0-9]+-)?AmazonEKS-Hours:perCluster",
            str(attributes.get("usagetype", "")),
        )
    ):
        return "eks_standard_cluster"
    if (
        family in {"Load Balancer-Application", "Load Balancer-Network"}
        and attributes.get("servicecode") == "AWSELB"
        and re.fullmatch(r"(?:[A-Z0-9]+-)?LoadBalancerUsage", str(attributes.get("usagetype", "")))
        and attributes.get("locationType") == "AWS Region"
        and attributes.get("groupDescription") == (
            "LoadBalancer hourly usage by Application Load Balancer"
            if family == "Load Balancer-Application"
            else "LoadBalancer hourly usage by Network Load Balancer"
        )
        and attributes.get("operation") == (
            "LoadBalancing:Application"
            if family == "Load Balancer-Application"
            else "LoadBalancing:Network"
        )
    ):
        return "alb_hourly" if family == "Load Balancer-Application" else "nlb_hourly"
    if (
        attributes.get("servicecode") == "AmazonVPC"
        and attributes.get("group") == "VPCPublicIPv4Address"
    ):
        return "public_ipv4"
    if (
        family == "Compute Instance"
        and attributes.get("instanceType")
        and attributes.get("operatingSystem") == "Linux"
        and attributes.get("tenancy") == "Shared"
        and attributes.get("capacitystatus") == "Used"
        and attributes.get("preInstalledSw") == "NA"
        and attributes.get("operation") == "RunInstances"
        and attributes.get("locationType") == "AWS Region"
    ):
        return "ec2_instance"
    if (
        family == "Database Instance"
        and attributes.get("instanceType")
        and attributes.get("databaseEngine") in {"Aurora MySQL", "Aurora PostgreSQL"}
        and attributes.get("locationType") == "AWS Region"
        and attributes.get("licenseModel") == "No license required"
        and attributes.get("deploymentOption") == "Single-AZ"
    ):
        # Standard and I/O-Optimized instance hours are separate products; UnusedBox (capacity
        # reservations) shares the family and stays out.
        usage_type = str(attributes.get("usagetype", ""))
        if re.fullmatch(r"(?:[A-Z0-9]+-)?InstanceUsage:db\.[a-z0-9]+\.[a-z0-9]+", usage_type):
            return "aurora_instance"
        if re.fullmatch(r"(?:[A-Z0-9]+-)?InstanceUsageIOOptimized:db\.[a-z0-9]+\.[a-z0-9]+", usage_type):
            return "aurora_instance_io_optimized"
        return None
    if (
        family == "Database Instance"
        and attributes.get("instanceType")
        and attributes.get("databaseEngine", "").lower()
        in {"mysql", "postgresql", "mariadb"}
        and attributes.get("locationType") == "AWS Region"
        and attributes.get("licenseModel") == "No license required"
        # Single-AZ and Multi-AZ instances use different usage types. UnusedBox, readable-standby
        # cluster and Aurora usage types are different products and stay out.
        and (
            (
                attributes.get("deploymentOption") == "Single-AZ"
                and re.fullmatch(r"(?:[A-Z0-9]+-)?InstanceUsage:db\.[a-z0-9]+\.[a-z0-9]+", str(attributes.get("usagetype", "")))
            )
            or (
                attributes.get("deploymentOption") == "Multi-AZ"
                and re.fullmatch(r"(?:[A-Z0-9]+-)?Multi-AZUsage:db\.[a-z0-9]+\.[a-z0-9]+", str(attributes.get("usagetype", "")))
            )
        )
    ):
        return "rds_instance"
    usage_type = str(attributes.get("usagetype", ""))
    if (
        family == "Cache Instance"
        and attributes.get("instanceType")
        and str(attributes.get("cacheEngine", "")).lower()
        in {"redis", "memcached", "valkey"}
        and attributes.get("locationType") == "AWS Region"
        # Outposts, Extended Support and SyncDurability products share the NodeUsage stem but carry
        # extra tokens in the usage type; only the plain on-demand node usage is a node-hour price.
        and re.fullmatch(r"(?:[A-Z0-9]+-)?NodeUsage:cache\.[a-z0-9]+\.[a-z0-9]+", usage_type)
    ):
        return "elasticache_instance"
    usage_type = str(attributes.get("usagetype", "")).lower()
    if family == "Compute" and attributes.get("servicecode") == "AmazonECS":
        architecture = str(attributes.get("cpuArchitecture", "")).upper()
        if (
            "fargate-arm-vcpu" in usage_type
            and "windows" not in usage_type
        ):
            return "fargate_arm_vcpu"
        if "fargate-arm-gb-hours" in usage_type:
            return "fargate_arm_memory"
        if (
            "fargate-vcpu-hours" in usage_type
            and "windows" not in usage_type
            and "arm" not in usage_type
        ):
            return "fargate_x86_vcpu"
        if (
            "fargate-gb-hours" in usage_type
            and "windows" not in usage_type
            and "arm" not in usage_type
        ):
            return "fargate_x86_memory"
    if (
        family == "Storage"
        and attributes.get("servicecode") == "AmazonEC2"
        and attributes.get("locationType") == "AWS Region"
        and attributes.get("operation") == ""
        and attributes.get("volumeApiName") in {"gp2", "gp3"}
        and re.fullmatch(
            rf"(?:[A-Z0-9]+-)?EBS:VolumeUsage\.{attributes['volumeApiName']}",
            str(attributes.get("usagetype", "")),
        )
    ):
        return "ebs_storage"
    if (
        family == "NAT Gateway"
        and attributes.get("operation") == "NatGateway"
        # Regional, Transit Gateway and Cloud WAN variants share this family but are different products.
        and re.fullmatch(r"(?:[A-Z0-9]+-)?NatGateway-Hours", str(attributes.get("usagetype", "")))
    ):
        return "nat_gateway"
    return None


def _normalize_region(
    products: Iterable[tuple[str, dict[str, Any]]],
    terms: Iterable[tuple[str, dict[str, Any]]],
    region: str,
    published_at: str | None,
) -> list[dict[str, Any]]:
    selected: dict[str, tuple[str, dict[str, str]]] = {}
    for sku, product in products:
        kind = _product_kind(product, region)
        if kind is None:
            continue
        attributes = product.get("attributes", {})
        selected_attrs = {
            key: str(attributes[key])
            for key in ATTRIBUTES_BY_KIND[kind]
            if key in attributes
        }
        if kind in GLOBAL_FIXED_FEE_KINDS:
            selected_attrs["regionCode"] = region
        selected[sku] = (kind, selected_attrs)

    rows: list[dict[str, Any]] = []
    for sku, sku_terms in terms:
        selected_product = selected.get(sku)
        if selected_product is None:
            continue
        kind, attributes = selected_product
        for term in sku_terms.values():
            for dimension in term.get("priceDimensions", {}).values():
                unit = dimension.get("unit")
                normalized_unit = "Hrs" if unit in {"Hrs", "hours", "Hours"} else unit
                fixed = FIXED_FEE_PRODUCTS.get(kind)
                allowed_units = {fixed[3]} if fixed is not None else {"Hrs", "GB-Mo"}
                if normalized_unit not in allowed_units or dimension.get("beginRange", "0") != FIXED_FEE_BEGIN_RANGES.get(kind, "0"):
                    continue
                if fixed is not None and dimension.get("endRange") != FIXED_FEE_END_RANGES.get(kind, "Inf"):
                    # A fixed fee is a single flat rate (or explicit base tier); other tiers are skipped.
                    continue
                if kind == "ebs_storage" and (
                    normalized_unit != "GB-Mo" or dimension.get("endRange") != "Inf"
                ):
                    continue
                if kind in {"redshift_node", "opensearch_node", "mq_broker"} and dimension.get("endRange") != "Inf":
                    continue
                raw_amount = dimension.get("pricePerUnit", {}).get("USD")
                try:
                    amount = float(raw_amount)
                except (TypeError, ValueError):
                    continue
                if amount < 0 or amount == float("inf") or amount != amount:
                    continue
                rows.append(
                    {
                        "kind": kind,
                        "attributes": attributes,
                        "sku": sku,
                        "unit": normalized_unit,
                        "amount": amount,
                        "currency": "USD",
                        "effective_date": term.get("effectiveDate"),
                        "description": str(dimension.get("description", "")),
                    }
                )
    if published_at:
        for row in rows:
            row["source_publication_date"] = published_at
    return rows


def _extract_region(index_path: Path, region: str) -> tuple[list[dict[str, Any]], str | None]:
    try:
        import ijson
    except ImportError as exc:
        raise RuntimeError(
            "The catalog builder requires ijson; install the 'catalog-build' extra."
        ) from exc

    published_at = _read_publication_date(index_path)
    with index_path.open("rb") as product_stream, index_path.open("rb") as term_stream:
        rows = _normalize_region(
            ijson.kvitems(product_stream, "products"),
            ijson.kvitems(term_stream, "terms.OnDemand"),
            region,
            published_at,
        )
    return rows, published_at


def validate_catalog_coverage(
    prices: list[dict[str, Any]], regions: list[str]
) -> None:
    available = {
        (row.get("attributes", {}).get("regionCode"), row.get("kind"))
        for row in prices
        if isinstance(row.get("attributes"), dict)
    }
    missing = {
        region: sorted(
            kind for kind in REQUIRED_CATALOG_KINDS if (region, kind) not in available
        )
        for region in regions
    }
    missing = {region: kinds for region, kinds in missing.items() if kinds}
    if missing:
        detail = "; ".join(
            f"{region}: {', '.join(kinds)}" for region, kinds in sorted(missing.items())
        )
        raise ValueError(f"AWS price catalog is missing required regional prices: {detail}")


def build_catalog(
    offer_files: dict[tuple[str, str], Path],
    output: Path,
    *,
    required_regions: list[str] | None = None,
) -> None:
    prices: list[dict[str, Any]] = []
    source_publication_dates: dict[str, str] = {}
    for (region, _service), index_path in sorted(offer_files.items()):
        region_rows, published_at = _extract_region(index_path, region)
        prices.extend(region_rows)
        if published_at and published_at > source_publication_dates.get(region, ""):
            source_publication_dates[region] = published_at

    if required_regions is not None:
        validate_catalog_coverage(prices, required_regions)

    payload = {
        "schema_version": 1,
        "generated_at": (
            max(source_publication_dates.values())
            if source_publication_dates
            else datetime.now(timezone.utc).isoformat()
        ),
        "source": "AWS public Price List offer files",
        "source_publication_dates": source_publication_dates,
        "prices": prices,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("wb") as raw_file:
        with gzip.GzipFile(fileobj=raw_file, mode="wb", mtime=0) as compressed:
            with io.TextIOWrapper(compressed, encoding="utf-8") as text:
                json.dump(payload, text, separators=(",", ":"), ensure_ascii=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", action="append", required=True, help="AWS region code.")
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    files = {
        (region, service): args.input_dir / region / f"{service}.json"
        for region in args.region
        for service in (
            "AmazonEC2",
            "AmazonRDS",
            "AmazonElastiCache",
            "AmazonECS",
            "AmazonVPC",
            "AWSELB",
            "AmazonEKS",
            "AmazonRedshift",
            "AmazonES",
            "awskms",
            "AWSSecretsManager",
            "AmazonCloudWatch",
            "AmazonCloudWatchGlobal",
            "AmazonRoute53",
            "awswaf",
            "awswafGlobal",
            "AmazonDynamoDB",
            "AmazonMQ",
        )
    }
    missing = [str(path) for path in files.values() if not path.is_file()]
    if missing:
        parser.error("Missing offer files: " + ", ".join(missing))
    build_catalog(files, args.output, required_regions=args.region)


if __name__ == "__main__":
    main()

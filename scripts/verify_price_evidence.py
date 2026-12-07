#!/usr/bin/env python3
"""Independently re-derive reference prices from raw AWS Price List offer files.

This script deliberately shares no selection code with the project. It streams the
official regional offer files, applies its own product selectors and records the
SKU, usage type, unit and USD rate it finds. The result is evidence that a model's
price selection can be compared against; it is not used to price anything.

Two kinds of evidence are written:

* ``components``: one reference price per named component (NAT hours, gp3 storage, ...).
* ``tables``: every priced row of an instance-style product (EC2, RDS, ElastiCache, Redshift,
  OpenSearch). Each table is stored with a SHA-256 digest; the rows themselves are written to
  a compressed side file so a mismatch can be reported row by row.

Usage types carry a region prefix (``EUC1-``). The prefix is derived from the offer data itself
(the gp2 volume usage type) instead of a hand-maintained table, so any region can be verified.
An open prefix pattern would also match feature prefixes such as ``TS-`` or ``Outposts-``.

Usage: python -m scripts.verify_price_evidence --out src/optimizemycosts/data/price-evidence.json
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import shutil
import tempfile
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import ijson

SCHEMA_VERSION = 2
BASE = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws"
DEFAULT_REGIONS = (
    "eu-central-1", "eu-west-1", "us-east-1", "us-west-2", "ap-southeast-1", "ap-northeast-1",
)
OFFERS = (
    "AmazonEC2", "AmazonVPC", "AWSELB", "AmazonRDS", "AmazonElastiCache", "AmazonRedshift", "AmazonES",
    "awskms", "AWSSecretsManager", "AmazonCloudWatch", "AmazonCloudWatchGlobal",
    "AmazonRoute53", "awswaf", "awswafGlobal", "AmazonDynamoDB", "AmazonMQ",
)
P = "{P}"  # region usage-type prefix placeholder
R = "{R}"  # full region code prefix placeholder ("eu-central-1-")

# component -> (offer, productFamily, regex the whole usagetype must match, expected unit)
SELECTORS: dict[str, tuple[str, str | None, str, str]] = {
    "nat_gateway_hours": ("AmazonEC2", "NAT Gateway", rf"^{P}NatGateway-Hours$", "Hrs"),
    "ebs_gp2_storage": ("AmazonEC2", "Storage", rf"^{P}EBS:VolumeUsage\.gp2$", "GB-Mo"),
    "ebs_gp3_storage": ("AmazonEC2", "Storage", rf"^{P}EBS:VolumeUsage\.gp3$", "GB-Mo"),
    "ebs_gp3_extra_iops": ("AmazonEC2", "System Operation", rf"^{P}EBS:VolumeP-IOPS\.gp3$", "IOPS-Mo"),
    "ebs_gp3_extra_throughput": (
        "AmazonEC2", "Provisioned Throughput", rf"^{P}EBS:VolumeP-Throughput\.gp3$", "GiBps-mo",
    ),
    # The Public IPv4 SKUs carry no productFamily; the usage group identifies them.
    "public_ipv4_in_use": ("AmazonVPC", None, rf"^{P}PublicIPv4:InUseAddress$", "Hrs"),
    "public_ipv4_idle": ("AmazonVPC", None, rf"^{P}PublicIPv4:IdleAddress$", "Hrs"),
    "alb_hours": ("AWSELB", "Load Balancer-Application", rf"^{P}LoadBalancerUsage$", "Hrs"),
    "vpc_interface_endpoint_hours": ("AmazonVPC", "VpcEndpoint", rf"^{P}VpcEndpoint-Hours$", "Hrs"),
    "vpn_connection_hours": (
        "AmazonVPC", "Cloud Connectivity", rf"^{P}VPN-Usage-Hours:ipsec\.1$", "Hrs",
    ),
    "transit_gateway_vpc_attachment_hours": (
        "AmazonVPC", None, rf"^{P}TransitGateway-Hours$", "hour",
    ),
    # KMS usage types carry the full region code ("eu-central-1-KMS-Keys") instead of the short prefix.
    "kms_key_month": ("awskms", "Encryption Key", rf"^{R}KMS-Keys$", "Keys"),
    "secretsmanager_secret_month": ("AWSSecretsManager", "Secret", rf"^{P}AWSSecretsManager-Secrets?$", "Secrets"),
    "cloudwatch_alarm_standard_month": ("AmazonCloudWatch", "Alarm", rf"^{P}CW:AlarmMonitorUsage$", "Alarms"),
    "cloudwatch_alarm_high_resolution_month": (
        "AmazonCloudWatch", "Alarm", rf"^{P}CW:HighResAlarmMonitorUsage$", "Alarms",
    ),
    "cloudwatch_alarm_composite_month": (
        "AmazonCloudWatch", "Alarm", rf"^{P}CW:CompositeAlarmMonitorUsage$", "Alarms",
    ),
    "cloudwatch_dashboard_month": (
        "AmazonCloudWatchGlobal", "Dashboard", r"^DashboardsUsageHour-Basic$", "Dashboards",
    ),
    "route53_hosted_zone_month": (
        "AmazonRoute53", "DNS Zone", r"^HostedZone$", "HostedZone",
    ),
    "route53_health_check_aws_month": (
        "AmazonRoute53", "DNS Health Check", r"^Health-Check-AWS$", "Mo",
    ),
    "route53_profile_hours": (
        "AmazonRoute53", "DNS Query", rf"^{P}DNS-ProfileBasePackage$", "hours",
    ),
    "wafv2_web_acl_month": (
        "awswaf", "Web Application Firewall", rf"^{P}WebACLV2$", "Month",
    ),
    "wafv2_web_acl_global_month": (
        "awswafGlobal", "Web Application Firewall", r"^Global-WebACLV2$", "Month",
    ),
    "dynamodb_provisioned_rcu_hours": (
        "AmazonDynamoDB", "Provisioned IOPS", rf"^{P}ReadCapacityUnit-Hrs$", "ReadCapacityUnit-Hrs",
    ),
    "dynamodb_provisioned_wcu_hours": (
        "AmazonDynamoDB", "Provisioned IOPS", rf"^{P}WriteCapacityUnit-Hrs$", "WriteCapacityUnit-Hrs",
    ),
    "nlb_hours": ("AWSELB", "Load Balancer-Network", rf"^{P}LoadBalancerUsage$", "Hrs"),
}
BEGIN_RANGES: dict[str, str] = {
    "route53_health_check_aws_month": "50",
    "dynamodb_provisioned_rcu_hours": "18600",
    "dynamodb_provisioned_wcu_hours": "18600",
}
# Extra attribute equality required next to the usage type; keeps Outposts and other locations out.
EXTRA_ATTRIBUTES: dict[str, dict[str, str]] = {
    "vpc_interface_endpoint_hours": {"endpointType": "PrivateLink", "operation": "VpcEndpoint"},
    "vpn_connection_hours": {"operation": "CreateVpnConnection"},
    "transit_gateway_vpc_attachment_hours": {
        "group": "AWSTransitGateway",
        "operation": "TransitGatewayVPC",
    },
    "alb_hours": {"locationType": "AWS Region", "operation": "LoadBalancing:Application"},
    "nlb_hours": {"locationType": "AWS Region", "operation": "LoadBalancing:Network"},
    "wafv2_web_acl_month": {"group": "Web ACL"},
    "wafv2_web_acl_global_month": {"group": "Web ACL"},
    "dynamodb_provisioned_rcu_hours": {"operation": "CommittedThroughput", "group": "DDB-ReadUnits"},
    "dynamodb_provisioned_wcu_hours": {"operation": "CommittedThroughput", "group": "DDB-WriteUnits"},
}

# table -> selector. ``usage`` maps a deployment/variant label to the usage-type stem that follows
# the region prefix; the instance type is appended as ``stem:<instanceType>``.
TABLES: dict[str, dict] = {
    "ec2_linux_shared": {
        "offer": "AmazonEC2", "family": "Compute Instance", "unit": "Hrs",
        "attributes": {
            "operation": "RunInstances", "operatingSystem": "Linux", "tenancy": "Shared",
            "capacitystatus": "Used", "preInstalledSw": "NA", "locationType": "AWS Region",
            "licenseModel": "No License required",
        },
        "usage": {"": "BoxUsage"}, "key": ("instanceType",),
        # AWS publishes the default instance type (m1.small) with the bare usage type "BoxUsage".
        "bare_usage_types": ("m1.small",),
    },
    "rds_open_source": {
        "offer": "AmazonRDS", "family": "Database Instance", "unit": "Hrs",
        "attributes": {"locationType": "AWS Region", "licenseModel": "No license required"},
        "engines": ("MySQL", "PostgreSQL", "MariaDB"),
        "usage": {"Single-AZ": "InstanceUsage", "Multi-AZ": "Multi-AZUsage"},
        "key": ("instanceType", "databaseEngine", "deploymentOption"),
        # RDS usage types abbreviate "xlarge" as "xl" for most, but not all, instance classes.
        "abbreviate_xlarge": True,
    },
    "aurora_standard_instance": {
        "offer": "AmazonRDS", "family": "Database Instance", "unit": "Hrs",
        "attributes": {
            "locationType": "AWS Region", "licenseModel": "No license required", "deploymentOption": "Single-AZ",
        },
        "engines": ("Aurora MySQL", "Aurora PostgreSQL"),
        "usage": {"Single-AZ": "InstanceUsage"}, "key": ("instanceType", "databaseEngine"),
        "abbreviate_xlarge": True,
    },
    "aurora_io_optimized_instance": {
        "offer": "AmazonRDS", "family": "Database Instance", "unit": "Hrs",
        "attributes": {
            "locationType": "AWS Region", "licenseModel": "No license required", "deploymentOption": "Single-AZ",
        },
        "engines": ("Aurora MySQL", "Aurora PostgreSQL"),
        "usage": {"Single-AZ": "InstanceUsageIOOptimized"}, "key": ("instanceType", "databaseEngine"),
        "abbreviate_xlarge": True,
    },
    "elasticache_node": {
        "offer": "AmazonElastiCache", "family": "Cache Instance", "unit": "Hrs",
        "attributes": {"locationType": "AWS Region"},
        "engines": ("Redis", "Memcached", "Valkey"),
        "usage": {"": "NodeUsage"}, "key": ("instanceType", "cacheEngine"),
    },
    "redshift_node": {
        "offer": "AmazonRedshift", "family": "Compute Instance", "unit": "Hrs",
        "attributes": {"locationType": "AWS Region", "operation": "RunComputeNode:0001"},
        "usage": {"": "Node"}, "key": ("instanceType",),
    },
    "opensearch_data_node": {
        "offer": "AmazonES", "family": "Amazon OpenSearch Service Instance", "unit": "Hrs",
        "attributes": {"locationType": "AWS Region", "operation": "ESDomain"},
        "usage": {"": "ESInstance"}, "key": ("instanceType",), "strip_suffix": ".search",
    },
    "mq_broker": {
        "offer": "AmazonMQ", "family": "Broker Instances", "unit": "Hrs",
        "attributes": {"locationType": "AWS Region", "operation": "CreateBroker:0001"},
        "engines": ("ActiveMQ", "RabbitMQ"),
        "usage": {
            "ActiveMQ:Single-AZ": "Single-AZUsage",
            "ActiveMQ:Multi-AZ": "Multi-AZUsage",
            "RabbitMQ:Single-AZ": "RabbitMQ-Single-InstanceUsage",
            "RabbitMQ:Multi-AZ": "RabbitMQ-3-InstanceUsage",
        },
        "key": ("instanceType", "brokerEngine", "deploymentOption"),
        "abbreviate_xlarge": True,
        "instance_prefix": "mq.",
    },
}

# Families kept while streaming products; everything else is skipped early.
RELEVANT_FAMILIES = {
    "AmazonEC2": {"NAT Gateway", "Storage", "System Operation", "Provisioned Throughput", "Compute Instance"},
    "AmazonVPC": {None, "VpcEndpoint", "Cloud Connectivity"},
    "AWSELB": {"Load Balancer-Application", "Load Balancer-Network"},
    "AmazonRDS": {"Database Instance"},
    "AmazonElastiCache": {"Cache Instance"},
    "AmazonRedshift": {"Compute Instance"},
    "AmazonES": {"Amazon OpenSearch Service Instance"},
    "awskms": {"Encryption Key"},
    "AWSSecretsManager": {"Secret"},
    "AmazonCloudWatch": {"Alarm"},
    "AmazonCloudWatchGlobal": {"Dashboard"},
    "AmazonRoute53": {"DNS Zone", "DNS Health Check", "DNS Query"},
    "awswaf": {"Web Application Firewall"},
    "awswafGlobal": {"Web Application Firewall"},
    "AmazonDynamoDB": {"Provisioned IOPS"},
    "AmazonMQ": {"Broker Instances"},
}
_VPC_GROUPS = {"VPCPublicIPv4Address", "VPCIPv4ContiguousBlocks", "AWSTransitGateway"}
_GP2 = re.compile(r"^(?P<prefix>(?:[A-Z0-9]+-)?)EBS:VolumeUsage\.gp2$")


def canonical_usd(value: str) -> str:
    return format(Decimal(value).normalize(), "f")


def table_digest(rows: list[list[str]]) -> str:
    text = "\n".join("\t".join(row) for row in sorted(rows))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _download(url: str, target: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "optimizemycosts-evidence/2"})
    with urllib.request.urlopen(request, timeout=300) as response, target.open("wb") as out:  # noqa: S310
        shutil.copyfileobj(response, out, 1 << 20)


def _table_candidate(spec: dict, attributes: dict) -> bool:
    if any(attributes.get(name) != value for name, value in spec["attributes"].items()):
        return False
    engines = spec.get("engines")
    engine_field = (
        "databaseEngine" if spec["offer"] == "AmazonRDS"
        else "brokerEngine" if spec["offer"] == "AmazonMQ"
        else "cacheEngine"
    )
    if engines is not None and attributes.get(engine_field) not in engines:
        return False
    return isinstance(attributes.get("instanceType"), str)


def _usage_regex(spec: dict, stem: str, instance_type: str, prefixes: tuple[str, ...]) -> re.Pattern:
    name = instance_type.removesuffix(spec["strip_suffix"]) if spec.get("strip_suffix") else instance_type
    variants = {name}
    if spec.get("abbreviate_xlarge"):
        variants.add(name.replace("xlarge", "xl"))
    options = "|".join(re.escape(v) for v in sorted(variants))
    prefix = "(?:" + "|".join(re.escape(p) for p in prefixes) + ")"
    suffix = rf"(?::(?:{options}))" + ("?" if instance_type in spec.get("bare_usage_types", ()) else "")
    return re.compile(rf"^{prefix}{re.escape(stem)}{suffix}$")


def _scan_offer(path: Path, offer: str, prefixes: tuple[str, ...] | None, region: str = "") -> dict:
    """One streaming pass over products, one over terms. ``prefixes`` is None for the EC2 offer,
    where it is derived from the data and returned."""
    with path.open("rb") as stream:
        version = next(ijson.items(stream, "version"), None)
    with path.open("rb") as stream:
        publication = next(ijson.items(stream, "publicationDate"), None)

    families = RELEVANT_FAMILIES[offer]
    products: dict[str, dict] = {}
    table_specs = {name: spec for name, spec in TABLES.items() if spec["offer"] == offer}
    with path.open("rb") as stream:
        for sku, product in ijson.kvitems(stream, "products"):
            family = product.get("productFamily")
            attributes = product.get("attributes", {})
            if family not in families:
                continue
            if offer == "AmazonVPC" and family is None and attributes.get("group") not in _VPC_GROUPS:
                continue
            if family == "Compute Instance" and not any(
                _table_candidate(spec, attributes) for spec in table_specs.values()
            ):
                continue
            if offer in {"AmazonRDS", "AmazonElastiCache", "AmazonES", "AmazonMQ"} and not any(
                _table_candidate(spec, attributes) for spec in table_specs.values()
            ):
                continue
            products[sku] = {"family": family, "attributes": attributes}

    if prefixes is None:
        found = {
            m.group("prefix") for p in products.values()
            if p["family"] == "Storage" and (m := _GP2.match(p["attributes"].get("usagetype", "")))
        }
        if len(found) != 1:
            raise RuntimeError(f"Cannot derive a unique region usage-type prefix: {sorted(found)}")
        prefixes = (found.pop(),)
    # The VPC offer of us-east-1 prefixes its usage types with USE1- although EC2 and ELB do not.
    # The VPC, CloudWatch and Secrets Manager offers may do the same; adding the alternative only widens
    # the match for those offers.
    effective = prefixes + (
        ("USE1-",) if offer in {"AmazonVPC", "AmazonCloudWatch", "AWSSecretsManager", "AmazonRoute53", "awswaf", "AmazonMQ"} and prefixes == ("",) else ()
    ) + (
        ("EUW1-",) if offer == "AmazonMQ" and prefixes == ("EU-",) else ()
    )
    prefix_regex = "(?:" + "|".join(re.escape(p) for p in effective) + ")"

    chosen: dict[str, list[str]] = {}
    for name, (sel_offer, family, pattern, _unit) in SELECTORS.items():
        if sel_offer != offer:
            continue
        extra = EXTRA_ATTRIBUTES.get(name, {})
        regex = re.compile(pattern.replace(P, prefix_regex).replace(R, re.escape(f"{region}-")))
        chosen[name] = [
            sku for sku, p in products.items()
            if p["family"] == family and regex.fullmatch(p["attributes"].get("usagetype", ""))
            and all(p["attributes"].get(k) == v for k, v in extra.items())
        ]

    table_skus: dict[str, dict[str, list[str]]] = {}
    for name, spec in table_specs.items():
        engine_field = "databaseEngine" if offer == "AmazonRDS" else "cacheEngine"
        selected: dict[str, list[str]] = {}
        for sku, p in products.items():
            attrs = p["attributes"]
            if p["family"] != spec["family"] or not _table_candidate(spec, attrs):
                continue
            if offer == "AmazonMQ":
                deployment = f"{attrs.get('brokerEngine', '')}:{attrs.get('deploymentOption', '')}"
            else:
                deployment = attrs.get("deploymentOption", "") if offer == "AmazonRDS" else ""
            stem = spec["usage"].get(deployment)
            if stem is None or (offer == "AmazonRDS" and deployment not in spec["usage"]):
                continue
            instance_name = spec.get("instance_prefix", "") + attrs["instanceType"]
            if not _usage_regex(spec, stem, instance_name, effective).fullmatch(attrs.get("usagetype", "")):
                continue
            key = "|".join(str(attrs.get(field, "")) for field in spec["key"])
            selected.setdefault(key, []).append(sku)
        table_skus[name] = selected

    wanted_skus = {sku for skus in chosen.values() for sku in skus} | {
        sku for table in table_skus.values() for skus in table.values() for sku in skus
    }
    rates: dict[str, list[dict]] = {}
    with path.open("rb") as stream:
        for sku, terms in ijson.kvitems(stream, "terms.OnDemand"):
            if sku not in wanted_skus:
                continue
            for term in terms.values():
                for dimension in term.get("priceDimensions", {}).values():
                    rates.setdefault(sku, []).append({
                        "unit": dimension.get("unit"),
                        "begin": dimension.get("beginRange"), "end": dimension.get("endRange"),
                        "usd": dimension.get("pricePerUnit", {}).get("USD"),
                        "effective_date": term.get("effectiveDate"),
                        "description": dimension.get("description"),
                    })

    components = {}
    for name, skus in chosen.items():
        unit = SELECTORS[name][3]
        expected_begin = BEGIN_RANGES.get(name, "0")
        found = [
            {**rate, "sku": sku, "usage_type": products[sku]["attributes"].get("usagetype")}
            for sku in skus for rate in rates.get(sku, []) if rate["unit"] == unit and rate["begin"] == expected_begin
        ]
        components[name] = {"expected_unit": unit, "candidates": found, "unique": len(found) == 1}

    tables: dict[str, dict] = {}
    for name, selected in table_skus.items():
        unit = TABLES[name]["unit"]
        rows: list[list[str]] = []
        ambiguous: list[str] = []
        for key, skus in sorted(selected.items()):
            qualifying = [
                (sku, rate) for sku in skus for rate in rates.get(sku, [])
                if rate["unit"] == unit and rate["begin"] == "0" and rate["usd"] is not None
            ]
            if len(qualifying) != 1:
                ambiguous.append(key)
                continue
            sku, rate = qualifying[0]
            rows.append([key, sku, canonical_usd(rate["usd"])])
        tables[name] = {"rows": rows, "ambiguous_keys": ambiguous}

    nat_usage_types = sorted({
        p["attributes"].get("usagetype", "").removeprefix(prefixes[0])
        for p in products.values() if p["family"] == "NAT Gateway"
    }) if offer == "AmazonEC2" else None
    result = {
        "offer": offer, "offer_version": version, "publication_date": publication,
        "components": components, "tables": tables, "prefixes": list(effective),
    }
    if nat_usage_types is not None:
        result["nat_family_usage_types"] = nat_usage_types
    return result


def verify_region(region: str, workdir: str, input_dir: str | None = None) -> dict:
    offers: list[dict] = []
    prefixes: tuple[str, ...] | None = None
    for offer in OFFERS:  # EC2 first: it provides the region prefix for the others
        if input_dir is not None:
            # Offer files that were already downloaded (<input-dir>/<region>/<offer>.json) are read, not removed.
            scanned = _scan_offer(Path(input_dir) / region / f"{offer}.json", offer, prefixes, region)
        else:
            target = Path(workdir) / f"{offer}-{region}.json"
            _download(f"{BASE}/{offer}/current/{region}/index.json", target)
            try:
                scanned = _scan_offer(target, offer, prefixes, region)
            finally:
                target.unlink(missing_ok=True)
        if prefixes is None:
            prefixes = (scanned["prefixes"][0],)
        offers.append(scanned)
    return {"region": region, "offers": offers}


def build_documents(results: list[dict]) -> tuple[dict, dict]:
    regions: dict[str, list[dict]] = {}
    table_rows: dict[str, dict[str, dict]] = {}
    summaries: dict[str, dict[str, dict]] = {}
    for item in sorted(results, key=lambda r: r["region"]):
        offers = []
        for offer in item["offers"]:
            tables = offer.pop("tables")
            for name, table in tables.items():
                table_rows.setdefault(item["region"], {})[name] = table
                summaries.setdefault(item["region"], {})[name] = {
                    "count": len(table["rows"]), "digest": table_digest(table["rows"]),
                    "ambiguous_keys": len(table["ambiguous_keys"]),
                }
            offers.append(offer)
        regions[item["region"]] = offers
    document = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "method": "Raw AWS Price List offer files, independent selectors in scripts/verify_price_evidence.py",
        "selectors": {
            name: {"offer": s[0], "product_family": s[1], "usage_type_regex": s[2], "unit": s[3],
                   **({"attributes": EXTRA_ATTRIBUTES[name]} if name in EXTRA_ATTRIBUTES else {})}
            for name, s in SELECTORS.items()
        },
        "table_selectors": {
            name: {k: (list(v) if isinstance(v, tuple) else v) for k, v in spec.items()}
            for name, spec in TABLES.items()
        },
        "tables": summaries,
        "regions": regions,
    }
    side = {"schema_version": SCHEMA_VERSION, "generated_at": document["generated_at"], "tables": table_rows}
    return document, side


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tables-out", type=Path, help="Defaults to price-evidence-tables.json.gz next to --out.")
    parser.add_argument("--region", action="append", dest="regions")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--input-dir", type=Path, help="Read already downloaded offer files instead of downloading.")
    args = parser.parse_args()
    regions = tuple(args.regions or DEFAULT_REGIONS)
    with tempfile.TemporaryDirectory(prefix="omc-evidence-") as workdir, ProcessPoolExecutor(
        max_workers=args.workers
    ) as pool:
        input_dir = str(args.input_dir) if args.input_dir else None
        results = list(pool.map(verify_region, regions, [workdir] * len(regions), [input_dir] * len(regions)))
    document, side = build_documents(results)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tables_out = args.tables_out or args.out.with_name("price-evidence-tables.json.gz")
    # mtime=0 keeps the compressed file reproducible for an unchanged price list.
    with tables_out.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as stream:
        stream.write(json.dumps(side, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    print(f"wrote {args.out} and {tables_out}")


if __name__ == "__main__":
    main()

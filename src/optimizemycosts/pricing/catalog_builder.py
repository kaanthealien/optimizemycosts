#!/usr/bin/env python3
"""Build a compact catalog from downloaded AWS regional offer files."""

from __future__ import annotations

import argparse
import gzip
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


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
    "elasticache_instance": ("instanceType", "regionCode", "cacheEngine"),
    "fargate_x86_vcpu": ("regionCode",),
    "fargate_x86_memory": ("regionCode",),
    "fargate_arm_vcpu": ("regionCode", "cpuArchitecture"),
    "fargate_arm_memory": ("regionCode", "cpuArchitecture"),
    "ebs_storage": ("regionCode", "volumeApiName"),
    "nat_gateway": ("regionCode",),
    "public_ipv4": ("regionCode", "group", "usagetype"),
}
REQUIRED_CATALOG_KINDS = frozenset(
    {
        "ec2_instance",
        "rds_instance",
        "elasticache_instance",
        "fargate_x86_vcpu",
        "fargate_x86_memory",
        "fargate_arm_vcpu",
        "fargate_arm_memory",
        "ebs_storage",
        "nat_gateway",
        "public_ipv4",
    }
)


def _read_publication_date(index_path: Path) -> str | None:
    import ijson

    with index_path.open("rb") as stream:
        return next(ijson.items(stream, "publicationDate"), None)


def _product_kind(product: dict[str, Any], region: str) -> str | None:
    attributes = product.get("attributes", {})
    if attributes.get("regionCode") != region:
        return None
    family = product.get("productFamily")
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
    ):
        return "ec2_instance"
    if (
        family == "Database Instance"
        and attributes.get("instanceType")
        and attributes.get("databaseEngine", "").lower()
        in {"mysql", "postgresql", "mariadb"}
        and "InstanceUsage:" in attributes.get("usagetype", "")
    ):
        return "rds_instance"
    usage_type = str(attributes.get("usagetype", ""))
    if (
        family == "Cache Instance"
        and attributes.get("instanceType")
        and str(attributes.get("cacheEngine", "")).lower()
        in {"redis", "memcached", "valkey"}
        and "nodeusage:" in usage_type.lower()
        and "extendedsupport" not in usage_type.lower()
    ):
        return "elasticache_instance"
    usage_type = str(attributes.get("usagetype", "")).lower()
    if family == "Compute":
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
        and attributes.get("volumeApiName", "").lower() in {"gp2", "gp3"}
    ):
        return "ebs_storage"
    if family == "NAT Gateway":
        return "nat_gateway"
    return None


def _extract_region(index_path: Path, region: str) -> tuple[list[dict[str, Any]], str | None]:
    try:
        import ijson
    except ImportError as exc:
        raise RuntimeError(
            "The catalog builder requires ijson; install the 'catalog-build' extra."
        ) from exc

    selected: dict[str, tuple[str, dict[str, str]]] = {}
    with index_path.open("rb") as stream:
        for sku, product in ijson.kvitems(stream, "products"):
            kind = _product_kind(product, region)
            if kind is None:
                continue
            attributes = product.get("attributes", {})
            selected[sku] = (
                kind,
                {
                    key: str(attributes[key])
                    for key in ATTRIBUTES_BY_KIND[kind]
                    if key in attributes
                },
            )

    rows: list[dict[str, Any]] = []
    with index_path.open("rb") as stream:
        for sku, sku_terms in ijson.kvitems(stream, "terms.OnDemand"):
            selected_product = selected.get(sku)
            if selected_product is None:
                continue
            kind, attributes = selected_product
            for term in sku_terms.values():
                for dimension in term.get("priceDimensions", {}).values():
                    unit = dimension.get("unit")
                    normalized_unit = "Hrs" if unit in {"Hrs", "hours"} else unit
                    if normalized_unit not in {"Hrs", "GB-Mo"} or dimension.get("beginRange", "0") != "0":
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
    return rows, _read_publication_date(index_path)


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
        )
    }
    missing = [str(path) for path in files.values() if not path.is_file()]
    if missing:
        parser.error("Missing offer files: " + ", ".join(missing))
    build_catalog(files, args.output, required_regions=args.region)


if __name__ == "__main__":
    main()

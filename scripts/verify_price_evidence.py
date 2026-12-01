#!/usr/bin/env python3
"""Independently re-derive reference prices from raw AWS Price List offer files.

This script deliberately shares no selection code with the project. It streams the
official regional offer files, applies its own product selectors and records the
SKU, usage type, unit and USD rate it finds. The result is evidence that a model's
price selection can be compared against; it is not used to price anything.

Usage: python -m scripts.verify_price_evidence --out src/optimizemycosts/data/price-evidence.json
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import tempfile
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import ijson

BASE = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws"
DEFAULT_REGIONS = (
    "eu-central-1", "eu-west-1", "us-east-1", "us-west-2", "ap-southeast-1", "ap-northeast-1",
)
# Usage types carry an explicit region prefix. An open pattern would also match feature prefixes
# such as "TS-" or "Outposts-", so the prefix is looked up per region.
REGION_PREFIX = {
    "us-east-1": ("", "USE1-"), "us-east-2": ("USE2-",), "us-west-1": ("USW1-",), "us-west-2": ("USW2-",),
    "eu-central-1": ("EUC1-",), "eu-west-1": ("EU-",), "eu-west-2": ("EUW2-",), "eu-west-3": ("EUW3-",),
    "eu-north-1": ("EUN1-",), "eu-south-1": ("EUS1-",), "ap-southeast-1": ("APS1-",), "ap-southeast-2": ("APS2-",),
    "ap-northeast-1": ("APN1-",), "ap-northeast-2": ("APN2-",), "ap-south-1": ("APS3-",),
    "ca-central-1": ("CAN1-",), "sa-east-1": ("SAE1-",),
}
_PREFIX = "{P}"

# component -> (offer, productFamily, regex that the whole usagetype must match, expected unit)
SELECTORS: dict[str, tuple[str, str | None, str, str]] = {
    "nat_gateway_hours": ("AmazonEC2", "NAT Gateway", rf"^{_PREFIX}NatGateway-Hours$", "Hrs"),
    "ebs_gp2_storage": ("AmazonEC2", "Storage", rf"^{_PREFIX}EBS:VolumeUsage\.gp2$", "GB-Mo"),
    "ebs_gp3_storage": ("AmazonEC2", "Storage", rf"^{_PREFIX}EBS:VolumeUsage\.gp3$", "GB-Mo"),
    "ebs_gp3_extra_iops": ("AmazonEC2", "System Operation", rf"^{_PREFIX}EBS:VolumeP-IOPS\.gp3$", "IOPS-Mo"),
    "ebs_gp3_extra_throughput": (
        "AmazonEC2", "Provisioned Throughput", rf"^{_PREFIX}EBS:VolumeP-Throughput\.gp3$", "GiBps-mo",
    ),
    # The Public IPv4 SKUs carry no productFamily; the usage group identifies them.
    "public_ipv4_in_use": ("AmazonVPC", None, rf"^{_PREFIX}PublicIPv4:InUseAddress$", "Hrs"),
    "public_ipv4_idle": ("AmazonVPC", None, rf"^{_PREFIX}PublicIPv4:IdleAddress$", "Hrs"),
    "alb_hours": ("AWSELB", "Load Balancer-Application", rf"^{_PREFIX}LoadBalancerUsage$", "Hrs"),
    "nlb_hours": ("AWSELB", "Load Balancer-Network", rf"^{_PREFIX}LoadBalancerUsage$", "Hrs"),
}
# Extra attribute equality required next to the usage type; keeps Outposts and other locations out.
EXTRA_ATTRIBUTES: dict[str, dict[str, str]] = {
    "alb_hours": {"locationType": "AWS Region", "operation": "LoadBalancing:Application"},
    "nlb_hours": {"locationType": "AWS Region", "operation": "LoadBalancing:Network"},
}
# Families inspected only to report what else exists next to a selected product.
CONTEXT_FAMILIES = {
    "AmazonEC2": {"NAT Gateway", "Storage", "System Operation", "Provisioned Throughput"},
    "AmazonVPC": {None},
    "AWSELB": {"Load Balancer-Application", "Load Balancer-Network"},
}
_VPC_GROUPS = {"VPCPublicIPv4Address", "VPCIPv4ContiguousBlocks"}


def _download(url: str, target: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "optimizemycosts-evidence/1"})
    with urllib.request.urlopen(request, timeout=120) as response, target.open("wb") as out:  # noqa: S310
        shutil.copyfileobj(response, out, 1 << 20)


def _scan_offer(path: Path, offer: str, region: str) -> dict:
    prefix = "(?:" + "|".join(re.escape(item) for item in REGION_PREFIX[region]) + ")"
    wanted = {name: spec for name, spec in SELECTORS.items() if spec[0] == offer}
    with path.open("rb") as stream:
        version = next(ijson.items(stream, "version"), None)
    with path.open("rb") as stream:
        publication = next(ijson.items(stream, "publicationDate"), None)
    context: dict[str, dict] = {}
    chosen: dict[str, list[str]] = {name: [] for name in wanted}
    with path.open("rb") as stream:
        for sku, product in ijson.kvitems(stream, "products"):
            family = product.get("productFamily")
            attributes = product.get("attributes", {})
            if family not in CONTEXT_FAMILIES[offer] or (
                offer == "AmazonVPC" and attributes.get("group") not in _VPC_GROUPS
            ):
                continue
            usage_type = attributes.get("usagetype", "")
            context[sku] = {"attributes": attributes,
                "sku": sku, "family": family, "usage_type": usage_type,
                "operation": attributes.get("operation"), "volume_api_name": attributes.get("volumeApiName"),
                "description_hint": attributes.get("groupDescription"), "group": attributes.get("group"),
                "region_code": attributes.get("regionCode"),
            }
            for name, (_, wanted_family, pattern, _unit) in wanted.items():
                extra = EXTRA_ATTRIBUTES.get(name, {})
                if (
                    family == wanted_family and re.fullmatch(pattern.replace("{P}", prefix), usage_type)
                    and all(attributes.get(key) == value for key, value in extra.items())
                ):
                    chosen[name].append(sku)
    selected = {sku for skus in chosen.values() for sku in skus}
    rates: dict[str, list[dict]] = {}
    with path.open("rb") as stream:
        for sku, terms in ijson.kvitems(stream, "terms.OnDemand"):
            if sku not in context or (sku not in selected and context[sku]["family"] != "NAT Gateway"):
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
    for name, (_, _family, _pattern, unit) in wanted.items():
        found = []
        for sku in chosen[name]:
            for rate in rates.get(sku, []):
                if rate["unit"] == unit and rate["begin"] == "0":
                    found.append({**rate, "sku": sku, "usage_type": context[sku]["usage_type"]})
        components[name] = {
            "expected_unit": unit,
            "candidates": found,
            "unique": len(found) == 1,
        }
    # Other products sharing the NAT Gateway family are not zonal NAT; keep only a summary.
    nat_family_usage_types = sorted({
        next(
            (context[sku]["usage_type"].removeprefix(p) for p in sorted(REGION_PREFIX[region], key=len, reverse=True)
             if p and context[sku]["usage_type"].startswith(p)),
            context[sku]["usage_type"],
        )
        for sku in context if context[sku]["family"] == "NAT Gateway"
    })
    return {
        "offer": offer, "offer_version": version, "publication_date": publication,
        "components": components,
        **({"nat_family_usage_types": nat_family_usage_types} if offer == "AmazonEC2" else {}),
    }


def verify_region(region: str, workdir: str) -> dict:
    result: dict = {"region": region, "offers": []}
    for offer in ("AmazonEC2", "AmazonVPC", "AWSELB"):
        target = Path(workdir) / f"{offer}-{region}.json"
        _download(f"{BASE}/{offer}/current/{region}/index.json", target)
        try:
            result["offers"].append(_scan_offer(target, offer, region))
        finally:
            target.unlink(missing_ok=True)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--region", action="append", dest="regions")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    regions = tuple(args.regions or DEFAULT_REGIONS)
    with tempfile.TemporaryDirectory(prefix="omc-evidence-") as workdir, ProcessPoolExecutor(
        max_workers=args.workers
    ) as pool:
        results = list(pool.map(verify_region, regions, [workdir] * len(regions)))
    document = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "method": "Raw AWS Price List offer files, independent selectors in scripts/verify_price_evidence.py",
        "selectors": {
            name: {"offer": s[0], "product_family": s[1], "usage_type_regex": s[2], "unit": s[3],
                   **({"attributes": EXTRA_ATTRIBUTES[name]} if name in EXTRA_ATTRIBUTES else {})}
            for name, s in SELECTORS.items()
        },
        "regions": {item["region"]: item["offers"] for item in sorted(results, key=lambda r: r["region"])},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

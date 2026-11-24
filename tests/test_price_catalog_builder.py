import gzip
import json

import pytest

from optimizemycosts.pricing.catalog_builder import (
    build_catalog,
    validate_catalog_coverage,
)


def _product(sku, family, attributes, price, unit, *, effective_date="2026-11-20T00:00:00Z"):
    return {
        "product": {
            "sku": sku,
            "productFamily": family,
            "attributes": attributes,
        },
        "terms": {
            "OnDemand": {
                sku: {
                    f"{sku}.term": {
                        "effectiveDate": effective_date,
                        "priceDimensions": {
                            f"{sku}.dimension": {
                                "unit": unit,
                                "beginRange": "0",
                                "pricePerUnit": {"USD": str(price)},
                                "description": "test price",
                            }
                        }
                    },
                }
            }
        },
    }


def _write_offer(path, products):
    offer = {
        "publicationDate": "2026-11-20T03:48:50Z",
        "products": {},
        "terms": {"OnDemand": {}},
    }
    for product in products:
        sku = product["product"]["sku"]
        offer["products"][sku] = product["product"]
        offer["terms"]["OnDemand"].update(product["terms"]["OnDemand"])
    path.write_text(json.dumps(offer), encoding="utf-8")


def test_builder_extracts_only_supported_regional_price_dimensions(tmp_path):
    region = "eu-central-1"
    offer_path = tmp_path / "AmazonEC2.json"
    _write_offer(
        offer_path,
        [
            _product(
                "ec2-linux",
                "Compute Instance",
                {
                    "instanceType": "m7i.large",
                    "regionCode": region,
                    "operatingSystem": "Linux",
                    "tenancy": "Shared",
                    "capacitystatus": "Used",
                    "preInstalledSw": "NA",
                    "operation": "RunInstances",
                },
                0.1,
                "Hrs",
            ),
            _product(
                "ec2-windows",
                "Compute Instance",
                {
                    "instanceType": "m7i.large",
                    "regionCode": region,
                    "operatingSystem": "Windows",
                    "tenancy": "Shared",
                    "capacitystatus": "Used",
                    "preInstalledSw": "NA",
                    "operation": "RunInstances",
                },
                0.2,
                "Hrs",
            ),
            _product(
                "ebs-gp3",
                "Storage",
                {"regionCode": region, "volumeApiName": "gp3"},
                0.08,
                "GB-Mo",
            ),
            _product(
                "rds-mysql",
                "Database Instance",
                {
                    "instanceType": "db.t3.medium",
                    "regionCode": region,
                    "databaseEngine": "MySQL",
                    "deploymentOption": "Single-AZ",
                    "usagetype": "EUC1-InstanceUsage:db.t3.medium",
                },
                0.08,
                "Hrs",
            ),
            _product(
                "rds-unused",
                "Database Instance",
                {
                    "instanceType": "db.t3.medium",
                    "regionCode": region,
                    "databaseEngine": "MySQL",
                    "deploymentOption": "Single-AZ",
                    "usagetype": "EUC1-UnusedBox:db.t3.medium",
                },
                0.08,
                "Hrs",
            ),
        ],
    )
    output = tmp_path / "catalog.json.gz"

    build_catalog({(region, "AmazonEC2"): offer_path}, output)

    catalog = json.loads(gzip.decompress(output.read_bytes()))
    assert catalog["source_publication_dates"] == {
        region: "2026-11-20T03:48:50Z"
    }
    assert {row["sku"] for row in catalog["prices"]} == {
        "ec2-linux",
        "ebs-gp3",
        "rds-mysql",
    }


def test_builder_includes_standard_elasticache_node_prices_not_extended_support(
    tmp_path,
):
    region = "eu-central-1"
    offer_path = tmp_path / "AmazonElastiCache.json"
    _write_offer(
        offer_path,
        [
            _product(
                "redis-standard",
                "Cache Instance",
                {
                    "instanceType": "cache.t3.small",
                    "regionCode": region,
                    "cacheEngine": "Redis",
                    "usagetype": "EUC1-NodeUsage:cache.t3.small",
                },
                0.038,
                "Hrs",
            ),
            _product(
                "redis-extended-support",
                "Cache Instance",
                {
                    "instanceType": "cache.t3.small",
                    "regionCode": region,
                    "cacheEngine": "Redis",
                    "usagetype": "EUC1-ExtendedSupportYr3-NodeUsage:cache.t3.small",
                },
                0.061,
                "Hrs",
            ),
            _product(
                "valkey-standard",
                "Cache Instance",
                {
                    "instanceType": "cache.t3.small",
                    "regionCode": region,
                    "cacheEngine": "Valkey",
                    "usagetype": "EUC1-NodeUsage:cache.t3.small",
                },
                0.0304,
                "Hrs",
            ),
        ],
    )
    output = tmp_path / "catalog.json.gz"

    build_catalog({(region, "AmazonElastiCache"): offer_path}, output)

    catalog = json.loads(gzip.decompress(output.read_bytes()))
    assert {row["sku"] for row in catalog["prices"]} == {
        "redis-standard",
        "valkey-standard",
    }


def test_builder_extracts_fargate_x86_and_arm_cpu_memory_prices(tmp_path):
    region = "eu-central-1"
    offer_path = tmp_path / "AmazonECS.json"
    _write_offer(
        offer_path,
        [
            _product(
                "x86-vcpu",
                "Compute",
                {
                    "regionCode": region,
                    "usagetype": "EUC1-Fargate-vCPU-Hours:perCPU",
                },
                0.04656,
                "hours",
            ),
            _product(
                "x86-memory",
                "Compute",
                {
                    "regionCode": region,
                    "usagetype": "EUC1-Fargate-GB-Hours",
                },
                0.00511,
                "hours",
            ),
            _product(
                "arm-vcpu",
                "Compute",
                {
                    "regionCode": region,
                    "usagetype": "EUC1-Fargate-ARM-vCPU-Hours:perCPU",
                    "cpuArchitecture": "ARM",
                },
                0.03725,
                "hours",
            ),
            _product(
                "arm-memory",
                "Compute",
                {
                    "regionCode": region,
                    "usagetype": "EUC1-Fargate-ARM-GB-Hours",
                    "cpuArchitecture": "ARM",
                },
                0.00409,
                "hours",
            ),
        ],
    )
    output = tmp_path / "catalog.json.gz"

    build_catalog({(region, "AmazonECS"): offer_path}, output)

    catalog = json.loads(gzip.decompress(output.read_bytes()))
    rows = {row["kind"]: row for row in catalog["prices"]}
    assert set(rows) == {
        "fargate_x86_vcpu",
        "fargate_x86_memory",
        "fargate_arm_vcpu",
        "fargate_arm_memory",
    }


def test_builder_extracts_in_use_and_idle_public_ipv4_rates(tmp_path):
    region = "eu-central-1"
    offer_path = tmp_path / "AmazonVPC.json"
    _write_offer(
        offer_path,
        [
            _product(
                "public-ipv4-in-use",
                None,
                {
                    "servicecode": "AmazonVPC",
                    "regionCode": region,
                    "group": "VPCPublicIPv4Address",
                    "usagetype": "EUC1-PublicIPv4:InUseAddress",
                },
                0.005,
                "Hrs",
            ),
            _product(
                "public-ipv4-idle",
                None,
                {
                    "servicecode": "AmazonVPC",
                    "regionCode": region,
                    "group": "VPCPublicIPv4Address",
                    "usagetype": "EUC1-PublicIPv4:IdleAddress",
                },
                0.005,
                "Hrs",
            ),
        ],
    )
    output = tmp_path / "catalog.json.gz"

    build_catalog({(region, "AmazonVPC"): offer_path}, output)

    catalog = json.loads(gzip.decompress(output.read_bytes()))
    assert {row["sku"] for row in catalog["prices"]} == {
        "public-ipv4-in-use",
        "public-ipv4-idle",
    }
    assert {row["kind"] for row in catalog["prices"]} == {"public_ipv4"}


def test_catalog_coverage_validation_rejects_missing_regional_price_kinds():
    with pytest.raises(ValueError, match="eu-central-1:.*ec2_instance"):
        validate_catalog_coverage([], ["eu-central-1"])


def test_builder_does_not_publish_catalog_with_incomplete_region_coverage(tmp_path):
    region = "eu-central-1"
    offer_path = tmp_path / "AmazonEC2.json"
    _write_offer(
        offer_path,
        [
            _product(
                "ec2-linux",
                "Compute Instance",
                {
                    "instanceType": "m7i.large",
                    "regionCode": region,
                    "operatingSystem": "Linux",
                    "tenancy": "Shared",
                    "capacitystatus": "Used",
                    "preInstalledSw": "NA",
                    "operation": "RunInstances",
                },
                0.1,
                "Hrs",
            )
        ],
    )
    output = tmp_path / "catalog.json.gz"

    with pytest.raises(ValueError, match="missing required regional prices"):
        build_catalog(
            {(region, "AmazonEC2"): offer_path},
            output,
            required_regions=[region],
        )

    assert not output.exists()


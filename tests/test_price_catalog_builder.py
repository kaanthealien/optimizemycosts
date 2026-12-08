import gzip
import json

import pytest

from optimizemycosts.pricing.catalog_builder import (
    build_catalog,
    validate_catalog_coverage,
)
from optimizemycosts.pricing.aws import PublicCatalogPricing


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
                                "endRange": "Inf",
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
                    "locationType": "AWS Region",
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
                    "locationType": "AWS Region",
                },
                0.2,
                "Hrs",
            ),
            _product(
                "ebs-gp3",
                "Storage",
                {
                    "regionCode": region, "volumeApiName": "gp3",
                    "servicecode": "AmazonEC2", "locationType": "AWS Region",
                    "operation": "", "usagetype": "EUC1-EBS:VolumeUsage.gp3",
                },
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
                    "locationType": "AWS Region",
                    "licenseModel": "No license required",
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
                    "locationType": "AWS Region",
                    "licenseModel": "No license required",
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


@pytest.mark.parametrize(
    ("region", "prefix"), [("eu-central-1", "EUC1-"), ("us-east-1", "")]
)
def test_builder_selects_only_flat_regional_ebs_storage(tmp_path, region, prefix):
    base = {
        "regionCode": region, "servicecode": "AmazonEC2",
        "locationType": "AWS Region", "operation": "",
    }
    products = [
        _product(volume, "Storage", {
            **base, "volumeApiName": volume,
            "usagetype": f"{prefix}EBS:VolumeUsage.{volume}",
        }, price, "GB-Mo")
        for volume, price in (("gp2", 0.1), ("gp3", 0.08))
    ]
    gp3 = {**base, "volumeApiName": "gp3", "usagetype": f"{prefix}EBS:VolumeUsage.gp3"}
    for sku, attributes, unit in [
        ("local-zone", {**gp3, "locationType": "AWS Local Zone"}, "GB-Mo"),
        ("outposts", {**gp3, "locationType": "AWS Outposts"}, "GB-Mo"),
        ("wrong-usage", {**gp3, "usagetype": f"{prefix}EBS:VolumeUsage.gp2"}, "GB-Mo"),
        ("operation", {**gp3, "operation": "other"}, "GB-Mo"),
        ("service", {**gp3, "servicecode": "Other"}, "GB-Mo"),
        ("wrong-unit", gp3, "Hrs"),
        ("tiered", gp3, "GB-Mo"),
    ]:
        products.append(_product(sku, "Storage", attributes, 0.5, unit))
    products[-1]["terms"]["OnDemand"]["tiered"]["tiered.term"]["priceDimensions"]["tiered.dimension"]["endRange"] = "100"
    offer = tmp_path / "AmazonEC2.json"
    _write_offer(offer, products)
    output = tmp_path / "catalog.json.gz"
    build_catalog({(region, "AmazonEC2"): offer}, output)

    catalog = json.loads(gzip.decompress(output.read_bytes()))
    assert {row["sku"] for row in catalog["prices"]} == {"gp2", "gp3"}
    pricing = PublicCatalogPricing(region=region, offline=True)
    pricing._catalog = catalog
    assert pricing.ebs_storage_quote("gp2").amount == 0.1
    assert pricing.ebs_storage_quote("gp3").amount == 0.08


def test_builder_selects_only_regional_alb_and_nlb_hourly_rates(tmp_path):
    region = "eu-central-1"
    offer_path = tmp_path / "AWSELB.json"
    products = []
    for sku, family, usage, operation, unit in [
        ("alb", "Load Balancer-Application", "EUC1-LoadBalancerUsage", "LoadBalancing:Application", "Hrs"),
        ("nlb", "Load Balancer-Network", "EUC1-LoadBalancerUsage", "LoadBalancing:Network", "Hrs"),
        ("outposts", "Load Balancer-Application", "EUC1-Outposts-LoadBalancerUsage", "LoadBalancing:Application", "Hrs"),
        ("trust-store", "Load Balancer-Network", "EUC1-TS-LoadBalancerUsage", "LoadBalancing:Network", "Hrs"),
        ("lcu", "Load Balancer-Application", "EUC1-LCUUsage", "LoadBalancing:Application", "LCU-Hrs"),
    ]:
        products.append(_product(
            sku, family,
            {
                "regionCode": region,
                "servicecode": "AWSELB",
                "usagetype": usage,
                "operation": operation,
                "locationType": "AWS Outposts" if sku == "outposts" else "AWS Region",
                "groupDescription": (
                    "TSM hourly usage by Network Load Balancer"
                    if sku == "trust-store"
                    else f"LoadBalancer hourly usage by {family.removeprefix('Load Balancer-')} Load Balancer"
                ),
            },
            0.027, unit,
        ))
    _write_offer(offer_path, products)
    ec2_offer_path = tmp_path / "AmazonEC2.json"
    _write_offer(ec2_offer_path, [
        _product("ec2-alb", "Load Balancer-Application", {
            "regionCode": region, "servicecode": "AmazonEC2",
            "usagetype": "EUC1-LoadBalancerUsage", "operation": "LoadBalancing:Application",
            "locationType": "AWS Region", "groupDescription": "LoadBalancer hourly usage by Application Load Balancer",
        }, 0.027, "Hrs", effective_date="2026-12-01T00:00:00Z"),
        _product("ec2-nlb", "Load Balancer-Network", {
            "regionCode": region, "servicecode": "AmazonEC2",
            "usagetype": "EUC1-LoadBalancerUsage", "operation": "LoadBalancing:Network",
            "locationType": "AWS Region", "groupDescription": "LoadBalancer hourly usage by Network Load Balancer",
        }, 0.027, "Hrs", effective_date="2026-12-01T00:00:00Z"),
    ])
    output = tmp_path / "catalog.json.gz"
    build_catalog({(region, "AWSELB"): offer_path, (region, "AmazonEC2"): ec2_offer_path}, output)

    rows = json.loads(gzip.decompress(output.read_bytes()))["prices"]
    assert {(row["sku"], row["kind"]) for row in rows} == {
        ("alb", "alb_hourly"),
        ("nlb", "nlb_hourly"),
    }


def test_builder_selects_unprefixed_us_east_regional_base_rate(tmp_path):
    offer_path = tmp_path / "AWSELB.json"
    _write_offer(offer_path, [
        _product("base", "Load Balancer-Application", {
            "regionCode": "us-east-1",
            "servicecode": "AWSELB",
            "usagetype": "LoadBalancerUsage",
            "operation": "LoadBalancing:Application",
            "locationType": "AWS Region",
            "groupDescription": "LoadBalancer hourly usage by Application Load Balancer",
        }, 0.0225, "Hrs"),
        _product("trust", "Load Balancer-Application", {
            "regionCode": "us-east-1",
            "servicecode": "AWSELB",
            "usagetype": "TS-LoadBalancerUsage",
            "operation": "LoadBalancing:Application",
            "locationType": "AWS Region",
            "groupDescription": "TS hourly usage by Application Load Balancer",
        }, 0.005, "Hrs"),
    ])
    output = tmp_path / "catalog.json.gz"
    build_catalog({("us-east-1", "AWSELB"): offer_path}, output)
    rows = json.loads(gzip.decompress(output.read_bytes()))["prices"]
    assert [row["sku"] for row in rows] == ["base"]


def test_builder_selects_eks_standard_region_cluster_hours_only(tmp_path):
    region = "us-east-1"
    offer_path = tmp_path / "AmazonEKS.json"
    base = {
        "regionCode": region,
        "servicecode": "AmazonEKS",
        "locationType": "AWS Region",
        "operation": "CreateOperation",
        "tiertype": "HAStandard",
    }
    _write_offer(offer_path, [
        _product("standard", "Compute", {**base, "usagetype": "AmazonEKS-Hours:perCluster"}, 0.1, "Hours"),
        _product("extended", "Compute", {**base, "usagetype": "AmazonEKS-Hours:extendedSupport", "operation": "ExtendedSupport"}, 0.5, "Hours"),
        _product("outposts", "Compute", {**base, "usagetype": "AmazonEKS-Local-Outposts-Hours:perCluster"}, 0.1, "Hours"),
        _product("eks-fargate", "Compute", {**base, "usagetype": "Fargate-vCPU-Hours:perCPU"}, 0.04, "hours"),
    ])
    output = tmp_path / "catalog.json.gz"
    build_catalog({(region, "AmazonEKS"): offer_path}, output)
    rows = json.loads(gzip.decompress(output.read_bytes()))["prices"]
    assert [(row["sku"], row["kind"], row["unit"]) for row in rows] == [
        ("standard", "eks_standard_cluster", "Hrs"),
    ]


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
                    "locationType": "AWS Region",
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
                    "locationType": "AWS Region",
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
                    "locationType": "AWS Region",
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
                    "servicecode": "AmazonECS",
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
                    "servicecode": "AmazonECS",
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
                    "servicecode": "AmazonECS",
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
                    "servicecode": "AmazonECS",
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


def test_builder_selects_only_flat_regional_redshift_compute_node_prices(tmp_path):
    region = "eu-central-1"
    attributes = {
        "servicecode": "AmazonRedshift",
        "regionCode": region,
        "locationType": "AWS Region",
        "instanceType": "ra3.xlplus",
        "operation": "RunComputeNode:0001",
        "usagetype": "EUC1-Node:ra3.xlplus",
    }
    products = [
        _product("node", "Compute Instance", attributes, 1.298, "Hrs"),
        _product("concurrency", "Compute Instance", {
            **attributes, "usagetype": "EUC1-ConcurrencyScaling:ra3.xlplus"
        }, 0.1, "Hrs"),
        _product("outposts", "Compute Instance", {
            **attributes, "locationType": "AWS Outposts"
        }, 0.2, "Hrs"),
        _product("tiered", "Compute Instance", attributes, 0.01, "Hrs"),
    ]
    for product in products:
        sku = product["product"]["sku"]
        dimension = product["terms"]["OnDemand"][sku][f"{sku}.term"]["priceDimensions"][f"{sku}.dimension"]
        dimension["endRange"] = "100" if sku == "tiered" else "Inf"
    offer_path = tmp_path / "AmazonRedshift.json"
    _write_offer(offer_path, products)
    output = tmp_path / "catalog.json.gz"
    build_catalog({(region, "AmazonRedshift"): offer_path}, output)
    rows = json.loads(gzip.decompress(output.read_bytes()))["prices"]
    assert [(row["sku"], row["kind"], row["amount"]) for row in rows] == [
        ("node", "redshift_node", 1.298)
    ]
    assert rows[0]["source_publication_date"] == "2026-11-20T03:48:50Z"


def test_builder_selects_only_standard_flat_opensearch_instance_rates(tmp_path):
    region = "eu-central-1"
    attributes = {
        "servicecode": "AmazonES", "regionCode": region, "locationType": "AWS Region",
        "instanceType": "m6g.large.search", "operation": "ESDomain",
        "usagetype": "EUC1-ESInstance:m6g.large",
    }
    family = "Amazon OpenSearch Service Instance"
    products = [
        _product("node", family, attributes, 0.1, "Hrs"),
        _product("extended", family, {**attributes, "usagetype": "EUC1-EnhancedOSExtendedSupport:m6g.large"}, 0.2, "Hrs"),
        _product("wrong-instance", family, {**attributes, "usagetype": "EUC1-ESInstance:m6g.xlarge"}, 0.3, "Hrs"),
        _product("outposts", family, {**attributes, "locationType": "AWS Outposts"}, 0.4, "Hrs"),
        _product("tiered", family, attributes, 0.01, "Hrs"),
    ]
    for product in products:
        sku = product["product"]["sku"]
        dimension = product["terms"]["OnDemand"][sku][f"{sku}.term"]["priceDimensions"][f"{sku}.dimension"]
        dimension["endRange"] = "100" if sku == "tiered" else "Inf"
    offer_path = tmp_path / "AmazonES.json"
    _write_offer(offer_path, products)
    output = tmp_path / "catalog.json.gz"
    build_catalog({(region, "AmazonES"): offer_path}, output)
    rows = json.loads(gzip.decompress(output.read_bytes()))["prices"]
    assert [(row["sku"], row["kind"], row["amount"]) for row in rows] == [
        ("node", "opensearch_node", 0.1)
    ]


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


def _kind(product_family, attributes, region="eu-central-1"):
    from optimizemycosts.pricing.catalog_builder import _product_kind

    return _product_kind(
        {"productFamily": product_family, "attributes": {"regionCode": region, "locationType": "AWS Region", **attributes}},
        region,
    )


def test_builder_keeps_single_and_multi_az_rds_and_drops_other_deployment_products():
    base = {"instanceType": "db.m6i.2xlarge", "databaseEngine": "PostgreSQL", "licenseModel": "No license required"}
    keep = [
        ("Single-AZ", "EUC1-InstanceUsage:db.m6i.2xl"),
        ("Multi-AZ", "EUC1-Multi-AZUsage:db.m6i.2xl"),
    ]
    for deployment, usage in keep:
        assert _kind("Database Instance", {**base, "deploymentOption": deployment, "usagetype": usage}) == "rds_instance"
    drop = [
        ("Single-AZ", "EUC1-UnusedBox:db.m6i.2xl"),
        ("Multi-AZ (readable standbys)", "EUC1-Multi-AZClusterUsage:db.m6i.2xl"),
        # The usage type must match the deployment option it is listed under.
        ("Multi-AZ", "EUC1-InstanceUsage:db.m6i.2xl"),
        ("Single-AZ", "EUC1-Multi-AZUsage:db.m6i.2xl"),
    ]
    for deployment, usage in drop:
        assert _kind("Database Instance", {**base, "deploymentOption": deployment, "usagetype": usage}) is None, usage
    # Aurora is a separate product with its own Standard and I/O-Optimized kinds; it never becomes rds_instance.
    aurora = {**base, "databaseEngine": "Aurora PostgreSQL", "deploymentOption": "Single-AZ"}
    assert _kind("Database Instance", {**aurora, "usagetype": "EUC1-InstanceUsage:db.m6i.2xl"}) == "aurora_instance"
    assert _kind("Database Instance", {**aurora, "usagetype": "EUC1-InstanceUsageIOOptimized:db.m6i.2xl"}) == (
        "aurora_instance_io_optimized"
    )
    for usage in ("EUC1-UnusedBox:db.m6i.2xl", "EUC1-Multi-AZUsage:db.m6i.2xl", "EUC1-InstanceUsage:db.serverless:x"):
        assert _kind("Database Instance", {**aurora, "usagetype": usage}) is None, usage
    assert _kind("Database Instance", {**aurora, "deploymentOption": "Multi-AZ",
                                       "usagetype": "EUC1-InstanceUsage:db.m6i.2xl"}) is None
    assert _kind("Database Instance", {**aurora, "licenseModel": "Bring your own license",
                                       "usagetype": "EUC1-InstanceUsage:db.m6i.2xl"}) is None
    assert _kind("Database Instance", {**base, "licenseModel": "Bring your own license",
                                       "deploymentOption": "Single-AZ", "usagetype": "EUC1-InstanceUsage:db.m6i.2xl"}) is None
    assert _kind("Database Instance", {**base, "locationType": "AWS Outposts",
                                       "deploymentOption": "Single-AZ", "usagetype": "EUC1-InstanceUsage:db.m6i.2xl"}) is None


def test_builder_keeps_only_plain_elasticache_node_usage():
    base = {"instanceType": "cache.m5.large", "cacheEngine": "Redis"}
    assert _kind("Cache Instance", {**base, "usagetype": "EUC1-NodeUsage:cache.m5.large"}) == "elasticache_instance"
    for usage in (
        "EUC1-Outpost-NodeUsage:cache.m5.large",
        "EUC1-SyncDurability-NodeUsage:cache.m5.large",
        "EUC1-ExtendedSupportYr1_Yr2-NodeUsage:cache.m5.large",
        "EUC1-ExtendedSupportYr3-NodeUsage:cache.m5.large",
    ):
        assert _kind("Cache Instance", {**base, "usagetype": usage}) is None, usage
    assert _kind("Cache Instance", {**base, "locationType": "AWS Outposts",
                                    "usagetype": "EUC1-NodeUsage:cache.m5.large"}) is None


def test_builder_keeps_only_regional_on_demand_ec2_rows():
    base = {"instanceType": "m5.large", "operatingSystem": "Linux", "tenancy": "Shared",
            "capacitystatus": "Used", "preInstalledSw": "NA", "operation": "RunInstances"}
    assert _kind("Compute Instance", base) == "ec2_instance"
    assert _kind("Compute Instance", {**base, "locationType": "AWS Outposts"}) is None
    assert _kind("Compute Instance", {**base, "operatingSystem": "Windows"}) is None
    assert _kind("Compute Instance", {**base, "capacitystatus": "UnusedCapacityReservation"}) is None

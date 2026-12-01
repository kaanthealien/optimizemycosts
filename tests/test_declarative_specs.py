"""Validation of the shipped declarative spec files."""

from pathlib import Path
import json

import pytest

from optimizemycosts.pricing.declarative import (
    evaluate_optimizations,
    load_categories,
    load_resource_specs_dir,
    load_specs,
    load_specs_dir,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SPECS_DIR = REPO_ROOT / "specs"

EXPECTED_RESOURCES = {
    "aws_instance",
    "aws_db_instance",
    "aws_elasticache_cluster",
    "aws_elasticache_replication_group",
    "aws_ebs_volume",
    "aws_nat_gateway",
    "aws_lb",
    "aws_eks_cluster",
    "aws_redshift_cluster",
    "aws_opensearch_domain",
    "aws_ecs_task_definition",
    "aws_s3_bucket",
}


def test_specs_directory_exists_and_populated():
    yaml_files = sorted(SPECS_DIR.glob("*.yaml"))
    assert yaml_files, "specs/ directory must contain at least one YAML file"


def test_all_shipped_specs_parse_individually():
    for path in sorted(SPECS_DIR.glob("*.yaml")):
        if path.name.startswith("_"):
            continue
        specs = load_specs(path)
        assert specs, f"{path.name} must define at least one resource"


def test_merged_specs_cover_expected_resources():
    merged = load_specs_dir(SPECS_DIR)
    assert set(merged) == EXPECTED_RESOURCES
    for resource, components in merged.items():
        assert components, f"{resource} must define components"
        for component in components:
            # Every component must carry the mandatory catalog anchors.
            assert component.service_code
            assert component.product_family
            assert component.unit
            assert component.usage_type_suffix
            assert component.filters


def test_known_service_codes():
    merged = load_specs_dir(SPECS_DIR)
    services = {c.service_code for specs in merged.values() for c in specs}
    assert services <= {
        "AmazonEC2", "AmazonRDS", "AmazonElastiCache", "AWSELB",
        "AmazonEKS", "AmazonRedshift", "AmazonES", "AmazonECS", "AmazonS3",
    }


def test_load_specs_dir_rejects_unknown_directory(tmp_path):
    with pytest.raises(ValueError, match="Specs directory not found"):
        load_specs_dir(tmp_path / "missing")


def test_load_specs_dir_rejects_duplicate_resources_across_files(tmp_path):
    (tmp_path / "a.yaml").write_text(
        "version: 1\n"
        "resources:\n"
        "  aws_instance:\n"
        "    components:\n"
        "      - name: compute\n"
        "        service_code: AmazonEC2\n"
        "        product_family: Compute Instance\n"
        "        filters: {operatingSystem: Linux}\n"
        "        usage_type_suffix: BoxUsage\n"
        "        unit: Hrs\n"
        "        quantity: {fixed: 730}\n"
    )
    (tmp_path / "b.yaml").write_text(
        "version: 1\n"
        "resources:\n"
        "  aws_instance:\n"
        "    components:\n"
        "      - name: compute\n"
        "        service_code: AmazonEC2\n"
        "        product_family: Compute Instance\n"
        "        filters: {operatingSystem: Linux}\n"
        "        usage_type_suffix: BoxUsage\n"
        "        unit: Hrs\n"
        "        quantity: {fixed: 730}\n"
    )
    with pytest.raises(ValueError, match="already defined in another spec file"):
        load_specs_dir(tmp_path)


def test_load_specs_dir_empty_directory_returns_empty(tmp_path):
    assert load_specs_dir(tmp_path) == {}


def test_ec2_spec_resolves_instance_type_attribute():
    merged = load_specs_dir(SPECS_DIR)
    components = merged["aws_instance"]
    compute = next(c for c in components if c.name == "compute_linux_ondemand")
    assert compute.filters["instanceType"] == {"attribute": "instance_type"}
    assert compute.quantity == {"fixed": 730}


def test_ebs_spec_resolves_size_attribute():
    merged = load_specs_dir(SPECS_DIR)
    storage = merged["aws_ebs_volume"][0]
    assert storage.filters["volumeApiName"]["map"] == {"gp2": "gp2", "gp3": "gp3"}
    assert storage.quantity == {"attribute": "size"}
    assert storage.unit == "GB-Mo"


def test_rds_spec_uses_attribute_map_for_deployment_option():
    merged = load_specs_dir(SPECS_DIR)
    rds_components = merged["aws_db_instance"]
    component = rds_components[0]
    assert isinstance(component.filters["deploymentOption"], dict)
    assert component.filters["deploymentOption"]["attribute"] == "multi_az"
    assert "False" in component.filters["deploymentOption"]["map"]
    assert "True" in component.filters["deploymentOption"]["map"]
    assert component.filters["deploymentOption"]["map"]["False"] == "Single-AZ"
    assert component.filters["deploymentOption"]["map"]["True"] == "Multi-AZ"
    assert component.usage_type_suffix["prefix_map"] == {
        "False": "InstanceUsage:", "True": "Multi-AZUsage:",
    }


def test_lb_spec_uses_attribute_map_for_product_family():
    merged = load_specs_dir(SPECS_DIR)
    lb_components = merged["aws_lb"]
    component = lb_components[0]
    assert isinstance(component.product_family, dict)
    assert component.product_family["attribute"] == "load_balancer_type"
    assert component.product_family["map"]["application"] == "Load Balancer-Application"
    assert component.product_family["map"]["network"] == "Load Balancer-Network"


def test_estimate_components_resolves_mapping(tmp_path):
    """estimate_components should correctly map HCL boolean to catalog string."""
    class FakeCatalog:
        def prices(self, service, region, **kwargs):
            assert kwargs["attributes"]["deploymentOption"] == "Multi-AZ"
            product = {
                "sku": "sku1", "productFamily": "Database Instance",
                "attributes": {
                    "regionCode": "eu-central-1", "instanceType": "db.t3.micro",
                    "deploymentOption": "Multi-AZ",
                    "usagetype": "EUC1-Multi-AZUsage",
                },
            }
            term = {
                "effectiveDate": "2026-01-01",
                "priceDimensions": {"d": {
                    "unit": "Hrs", "beginRange": "0", "endRange": "Inf",
                    "pricePerUnit": {"USD": "0.2"},
                }},
            }
            return {
                "products": [{"product": product, "terms": {"OnDemand": {"term": term}}}],
                "next_offset": None, "publication_date": "2026-01-01", "warnings": [],
            }

    from optimizemycosts.pricing.declarative import ComponentSpec, estimate_components
    spec = ComponentSpec(
        name="instance_ondemand",
        service_code="AmazonRDS",
        product_family="Database Instance",
        filters={
            "instanceType": {"attribute": "instance_class"},
            "deploymentOption": {
                "attribute": "multi_az",
                "map": {"False": "Single-AZ", "True": "Multi-AZ"},
            },
        },
        usage_type_suffix={
            "attribute": "multi_az",
            "map": {"False": "InstanceUsage", "True": "Multi-AZUsage"},
        },
        unit="Hrs",
        quantity={"fixed": 730},
    )
    amount, details, warnings = estimate_components(
        FakeCatalog(), "eu-central-1",
        {"instance_class": "db.t3.micro", "multi_az": True},
        1, (spec,),
    )
    assert amount == 0.2 * 730
    assert not warnings


def test_categories_yaml_matches_zero_cost_resources():
    categories = load_categories(SPECS_DIR / "_categories.yaml")
    assert categories.matches("aws_iam_role")
    assert categories.matches("aws_security_group")
    assert categories.matches("aws_subnet")
    assert categories.matches("aws_internet_gateway")
    assert not categories.matches("aws_instance")
    assert not categories.matches("aws_s3_bucket")
    assert not categories.matches("aws_vpc_endpoint")
    assert not categories.matches("aws_route53_zone")
    assert not categories.matches("aws_ssm_parameter")


def test_shipped_ec2_and_ebs_specs_match_actual_usage_type_shapes(tmp_path, monkeypatch):
    from optimizemycosts.pricing.declarative import estimate_components
    from optimizemycosts.pricing.offer_catalog import OfferCatalog

    products = {
        "ec2": {
            "sku": "ec2", "productFamily": "Compute Instance",
            "attributes": {
                "regionCode": "eu-central-1", "instanceType": "m5.large",
                "operatingSystem": "Linux", "tenancy": "Shared", "capacitystatus": "Used",
                "preInstalledSw": "NA", "operation": "RunInstances",
                "usagetype": "EUC1-BoxUsage:m5.large",
            },
        },
        "ebs": {
            "sku": "ebs", "productFamily": "Storage",
            "attributes": {
                "regionCode": "eu-central-1", "volumeApiName": "gp3",
                "usagetype": "EUC1-EBS:VolumeUsage.gp3",
            },
        },
    }
    terms = {
        sku: {"term": {
            "effectiveDate": "2026-01-01",
            "priceDimensions": {"price": {
                "unit": unit, "beginRange": "0", "endRange": "Inf",
                "pricePerUnit": {"USD": price},
            }},
        }} for sku, unit, price in (("ec2", "Hrs", "0.1"), ("ebs", "GB-Mo", "0.08"))
    }
    raw, database = tmp_path / "offer.json", tmp_path / "offer.sqlite3"
    raw.write_text(json.dumps({
        "offerCode": "AmazonEC2", "publicationDate": "2026-01-01",
        "products": products, "terms": {"OnDemand": terms},
    }))
    OfferCatalog._build_database(raw, database, "AmazonEC2", "eu-central-1")
    catalog = OfferCatalog(cache_dir=tmp_path, offline=True)
    monkeypatch.setattr(catalog, "fetch", lambda service, region: (
        database, {"publicationDate": "2026-01-01"},
    ))
    specs = load_specs_dir(SPECS_DIR)
    assert estimate_components(catalog, "eu-central-1", {"instance_type": "m5.large"}, 1, specs["aws_instance"])[0] == 73
    assert estimate_components(catalog, "eu-central-1", {"type": "gp3", "size": 100}, 1, specs["aws_ebs_volume"])[0] == 8
    with pytest.raises(ValueError, match="no catalog mapping"):
        estimate_components(catalog, "eu-central-1", {"type": "io1", "size": 100}, 1, specs["aws_ebs_volume"])


def test_shipped_rds_rule_matches_actual_single_and_multi_az_catalog_shapes(tmp_path, monkeypatch):
    from optimizemycosts.pricing.declarative import estimate_components, validate_resource_configuration
    from optimizemycosts.pricing.offer_catalog import OfferCatalog

    products = {}
    terms = {}
    for sku, deployment, usage in (
        ("single", "Single-AZ", "EUC1-InstanceUsage:db.t3.medium"),
        ("multi", "Multi-AZ", "EUC1-Multi-AZUsage:db.t3.medium"),
    ):
        products[sku] = {
            "sku": sku, "productFamily": "Database Instance",
            "attributes": {
                "regionCode": "eu-central-1", "instanceType": "db.t3.medium",
                "databaseEngine": "MySQL", "deploymentOption": deployment,
                "licenseModel": "No license required", "usagetype": usage,
            },
        }
        terms[sku] = {"term": {
            "effectiveDate": "2026-01-01",
            "priceDimensions": {"price": {
                "unit": "Hrs", "beginRange": "0", "endRange": "Inf",
                "pricePerUnit": {"USD": "0.1" if sku == "single" else "0.2"},
            }},
        }}
    raw, database = tmp_path / "rds.json", tmp_path / "rds.sqlite3"
    raw.write_text(json.dumps({
        "offerCode": "AmazonRDS", "publicationDate": "2026-01-01",
        "products": products, "terms": {"OnDemand": terms},
    }))
    OfferCatalog._build_database(raw, database, "AmazonRDS", "eu-central-1")
    catalog = OfferCatalog(cache_dir=tmp_path, offline=True)
    monkeypatch.setattr(catalog, "fetch", lambda service, region: (
        database, {"publicationDate": "2026-01-01"},
    ))
    spec = load_resource_specs_dir(SPECS_DIR)["aws_db_instance"]
    for multi_az, expected in ((False, 73), (True, 146)):
        values = {"engine": "mysql", "instance_class": "db.t3.medium", "multi_az": multi_az}
        validate_resource_configuration(spec, values)
        assert estimate_components(catalog, "eu-central-1", values, 1, spec.components)[0] == expected
    with pytest.raises(ValueError, match="multi_az"):
        validate_resource_configuration(spec, {"multi_az": "False"})


def test_optimization_catalog_failure_is_reported():
    from optimizemycosts.pricing.offer_catalog import OfferCatalogError

    class Catalog:
        def prices(self, *args, **kwargs):
            raise OfferCatalogError("Alternative shard unavailable.")

    warnings = []
    spec = load_resource_specs_dir(SPECS_DIR)["aws_instance"]
    recommendations = evaluate_optimizations(
        Catalog(), "eu-central-1", {"instance_type": "m5.large"}, 1, 73, spec, warnings,
    )
    assert recommendations == []
    assert warnings == ["Optimization graviton_upgrade unavailable: Alternative shard unavailable."]


def test_builtin_guards_reject_unsupported_configuration_before_querying(tmp_path):
    from optimizemycosts.pricing.aws import PublicCatalogPricing
    from optimizemycosts.scanner.static_cost import estimate_root_module

    class Catalog:
        def prices(self, *args, **kwargs):
            raise AssertionError("Unsupported configurations must not query a catalog.")

    (tmp_path / "main.tf").write_text("""
        resource "aws_instance" "dedicated" { instance_type = "m5.large" tenancy = "dedicated" }
        resource "aws_instance" "spot" { instance_type = "m5.large" instance_market_options {} }
        resource "aws_instance" "unknown" { instance_type = "m5.large" tenancy = var.tenancy }
        resource "aws_nat_gateway" "private" { connectivity_type = "private" }
        resource "aws_eks_cluster" "outpost" { outpost_config {} }
        resource "aws_ebs_volume" "extra" { type = "gp3" size = 100 iops = 6000 throughput = 125 }
        resource "aws_ebs_volume" "unknown" { type = "gp3" size = 100 iops = var.iops throughput = 125 }
        resource "aws_redshift_cluster" "warehouse" { node_type = "ra3.xlplus" }
        resource "aws_ecs_task_definition" "task" { cpu = "1024" memory = "2048" }
        resource "aws_elasticache_replication_group" "cache" { node_type = "cache.t3.micro" }
    """)
    report = estimate_root_module(
        tmp_path, PublicCatalogPricing(offline=True), usage_catalog=Catalog(),
        resource_specs=load_resource_specs_dir(SPECS_DIR),
    )
    rows = {row["address"]: row for row in report["resources"]}
    assert len(rows) == 10
    for address, row in rows.items():
        if address == "aws_ecs_task_definition.task":
            # A task definition has no charge; its tasks are priced through the service.
            assert row["status"] == "no-direct-charge" and row["monthly_usd"] == 0.0
            continue
        assert row["monthly_usd"] is None
        assert row["status"] == "unknown"
    assert "tenancy" in rows["aws_instance.dedicated"]["reason"]
    assert "instance_market_options" in rows["aws_instance.spot"]["reason"]
    assert "outpost_config" in rows["aws_eks_cluster.outpost"]["reason"]
    assert "iops" in rows["aws_ebs_volume.extra"]["reason"]
    assert "node" in rows["aws_redshift_cluster.warehouse"]["reason"]


def test_guard_evaluation_does_not_guess_conditions_or_coerce_values():
    from optimizemycosts.pricing.declarative import validate_resource_configuration

    specs = load_resource_specs_dir(SPECS_DIR)
    ebs = specs["aws_ebs_volume"]
    validate_resource_configuration(ebs, {"type": "gp2", "size": 20})
    validate_resource_configuration(ebs, {"type": "gp3", "size": 20, "iops": 3000, "throughput": 125})
    for attrs in (
        {"type": "${var.type}", "iops": 3000, "throughput": 125},
        {"type": "gp3", "iops": "3000", "throughput": 125},
        {"type": "gp3", "iops": 3000},
    ):
        with pytest.raises(ValueError):
            validate_resource_configuration(ebs, attrs)


def test_nat_scenario_rejects_regional_and_masked_availability_without_catalog_query():
    from optimizemycosts.scanner.declarative_plan import scenario_finding

    class Catalog:
        def prices(self, *args, **kwargs):
            raise AssertionError("Unsupported configurations must not query a catalog.")

    spec = load_resource_specs_dir(SPECS_DIR)["aws_nat_gateway"]
    for data in (
        {"before": None, "after": {"availability_mode": "regional"}},
        {"before": None, "after": {}, "after_unknown": {"availability_mode": True}},
        {"before": None, "after": {"availability_mode": "zonal"}, "after_sensitive": True},
    ):
        finding = scenario_finding(
            Catalog(), spec.components, "aws_nat_gateway", "aws_nat_gateway.test",
            ["create"], data, "plan.json", "us-east-2", spec,
        )
        assert finding.optimized_monthly_cost is None


def test_resource_specs_categories_and_optimizations():
    resource_specs = load_resource_specs_dir(SPECS_DIR)
    assert resource_specs["aws_instance"].category == "provisioned"
    assert resource_specs["aws_instance"].optimizations
    assert resource_specs["aws_ebs_volume"].category == "provisioned"
    assert resource_specs["aws_ebs_volume"].optimizations
    assert resource_specs["aws_db_instance"].category == "provisioned"
    assert resource_specs["aws_db_instance"].optimizations
    assert resource_specs["aws_s3_bucket"].category == "usage_based"


def test_evaluate_optimizations_and_three_tier_static_estimate(tmp_path):
    from optimizemycosts.pricing.aws import PublicCatalogPricing
    from optimizemycosts.scanner.static_cost import estimate_root_module

    class MockCatalog:
        def prices(self, service, region, *, product_family=None, attributes=None, usage_suffix=None, **kw):
            attrs = attributes or {}
            if service == "AmazonEC2" and product_family == "Compute Instance":
                rate = {"m5.large": "0.10", "m6g.large": "0.08"}[attrs["instanceType"]]
                sku = f"SKU-{attrs['instanceType']}"
                unit = "Hrs"
            elif service == "AmazonEC2" and product_family == "Storage":
                rate = {"gp2": "0.10", "gp3": "0.08"}[attrs["volumeApiName"]]
                sku = f"SKU-{attrs['volumeApiName']}"
                unit = "GB-Mo"
            elif service == "AmazonS3" and product_family == "Storage":
                rate = "0.023"
                sku = "SKU-S3-STD"
                unit = "GB-Mo"
            else:
                raise AssertionError(f"Unexpected catalog query: {service}, {product_family}, {attrs}")
            return {
                "publication_date": "2026-01-01",
                "next_offset": None,
                "warnings": [],
                "products": [{
                    "product": {
                        "sku": sku,
                        "productFamily": product_family,
                        "attributes": {**attrs, "usagetype": usage_suffix},
                    },
                    "terms": {
                        "OnDemand": {
                            f"{sku}.JRTCKXETXF": {
                                "offerTermCode": "JRTCKXETXF",
                                "effectiveDate": "2026-01-01",
                                "priceDimensions": {
                                    f"{sku}.JRTCKXETXF.6YS6EN2CT7": {
                                        "beginRange": "0",
                                        "endRange": "Inf",
                                        "unit": unit,
                                        "pricePerUnit": {"USD": rate},
                                    }
                                },
                            }
                        }
                    },
                }],
            }

    (tmp_path / "main.tf").write_text("""
        provider "aws" { region = "eu-central-1" }
        resource "aws_instance" "api" { instance_type = "m5.large" }
        resource "aws_ebs_volume" "vol" { type = "gp2" size = 100 }
        resource "aws_s3_bucket" "assets" { bucket = "my-assets" }
        resource "aws_security_group" "web" { name = "web-sg" }
    """)

    resource_specs = load_resource_specs_dir(SPECS_DIR)
    categories = load_categories(SPECS_DIR / "_categories.yaml")
    report = estimate_root_module(
        tmp_path,
        PublicCatalogPricing(region="eu-central-1"),
        usage_catalog=MockCatalog(),
        resource_specs=resource_specs,
        zero_cost_categories=categories,
    )
    rows = {r["address"]: r for r in report["resources"]}

    # 1. Provisioned + Graviton optimization
    api = rows["aws_instance.api"]
    assert api["category"] == "provisioned"
    assert api["monthly_usd"] == 73.0
    assert api["recommendations"][0]["alternative"] == "m6g.large"
    assert api["recommendations"][0]["alternative_monthly_usd"] == 58.4
    assert api["recommendations"][0]["monthly_savings_usd"] == 14.6

    # 2. Provisioned + gp2 -> gp3 optimization
    vol = rows["aws_ebs_volume.vol"]
    assert vol["category"] == "provisioned"
    assert vol["monthly_usd"] == 10.0
    assert vol["recommendations"][0]["alternative"] == "gp3"
    assert vol["recommendations"][0]["alternative_monthly_usd"] == 8.0
    assert vol["recommendations"][0]["monthly_savings_usd"] == 2.0

    # 3. Usage cannot be inferred from configuration.
    s3 = rows["aws_s3_bucket.assets"]
    assert s3["monthly_usd"] is None
    assert "explicit quantities" in s3["reason"]

    # 4. Zero-cost configuration resource
    sg = rows["aws_security_group.web"]
    assert sg["category"] == "zero_cost"
    assert sg["monthly_usd"] == 0.0
    assert sg["status"] == "no-direct-charge"

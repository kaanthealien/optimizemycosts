"""Validation of the shipped declarative spec files."""

from pathlib import Path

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
    assert storage.filters["volumeApiName"] == {"attribute": "type", "default": "gp2"}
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
    # usage_type_suffix is also mapped
    assert isinstance(component.usage_type_suffix, dict)
    assert component.usage_type_suffix["map"]["False"] == "InstanceUsage"
    assert component.usage_type_suffix["map"]["True"] == "Multi-AZUsage"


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

    # 3. Usage-based baseline (S3 100 GB-Mo)
    s3 = rows["aws_s3_bucket.assets"]
    assert s3["category"] == "usage_based"
    assert s3["monthly_usd"] == 2.3

    # 4. Zero-cost configuration resource
    sg = rows["aws_security_group.web"]
    assert sg["category"] == "zero_cost"
    assert sg["monthly_usd"] == 0.0
    assert sg["status"] == "no-direct-charge"

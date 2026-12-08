import json
import shutil
from decimal import Decimal
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.aws import CatalogPrice, PublicCatalogPricing
from optimizemycosts.pricing.declarative import load_specs
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError
from optimizemycosts.pricing.usage import load_usage
from optimizemycosts.scanner.static_cost import estimate_root_module


class FixturePricing:
    region = "eu-central-1"
    source_name = "test catalog"
    catalog_published_at = "2026-01-01"
    pricing_checked_at = None

    def available(self):
        return True

    def on_demand_hourly_quote(self, instance_type, region):
        prices = {"t3.micro": 0.1, "t4g.micro": 0.08, "t3.small": 0.2}
        amount = prices.get(instance_type)
        if amount is None:
            return None
        return CatalogPrice(amount, "USD", "Hrs", "2026-01-01", "test", instance_type)


def test_flow_log_static_cost_is_not_reported_as_free(tmp_path):
    (tmp_path / "main.tf").write_text('resource "aws_flow_log" "example" {}')
    row = estimate_root_module(tmp_path, FixturePricing())["resources"][0]
    assert row["status"] == "unknown"
    assert row["monthly_usd"] is None


def test_declarative_specs_use_resolved_attributes_and_resource_region(tmp_path):
    class Catalog:
        def prices(self, service, region, **kwargs):
            assert (service, region) == ("ExampleService", "us-west-2")
            assert kwargs["attributes"] == {"regionCode": region, "instanceType": "large"}
            product = {
                "sku": "sku", "productFamily": "Compute",
                "attributes": {**kwargs["attributes"], "usagetype": "USW2-InstanceHours"},
            }
            term = {
                "effectiveDate": "2026-01-01",
                "priceDimensions": {"hour": {
                    "unit": "Hrs", "beginRange": "0", "endRange": "Inf",
                    "pricePerUnit": {"USD": "0.1"},
                }},
            }
            return {
                "products": [{"product": product, "terms": {"OnDemand": {"term": term}}}],
                "next_offset": None, "publication_date": "2026-01-01", "warnings": [],
            }

    (tmp_path / "main.tf").write_text("""
        provider "aws" { region = "us-west-2" }
        resource "aws_example_service" "server" { instance_type = "large" count = 2 }
        resource "aws_example_service" "unknown" { instance_type = var.size }
    """)
    spec = tmp_path / "spec.yaml"
    spec.write_text("""
version: 1
resources:
  aws_example_service:
    components:
      - name: compute
        service_code: ExampleService
        product_family: Compute
        filters:
          instanceType: {attribute: instance_type}
        usage_type_suffix: InstanceHours
        unit: Hrs
        quantity: {fixed: 730}
""")
    rows = {row["address"]: row for row in estimate_root_module(
        tmp_path, FixturePricing(), specs=load_specs(spec), usage_catalog=Catalog(),
    )["resources"]}
    row = rows["aws_example_service.server"]
    assert row["status"] == "manual-scenario"
    assert row["monthly_usd"] == 146
    assert row["catalog_pricing"]["components"]["compute"]["quantity"] == 1460
    assert "not verified" in row["reason"]
    assert rows["aws_example_service.unknown"]["monthly_usd"] is None
    assert "not a resolved string" in rows["aws_example_service.unknown"]["reason"]


def test_declarative_specs_reject_duplicate_keys_and_need_raw_catalog(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("version: 1\nversion: 1\nresources: {}\n")
    with pytest.raises(ValueError, match="duplicate spec key"):
        load_specs(path)
    path.write_text("""
version: 1
resources:
  aws_example_service:
    components:
      - name: compute
        service_code: ExampleService
        product_family: Compute
        filters: {instanceType: large}
        usage_type_suffix: InstanceHours
        unit: Hrs
        quantity: {fixed: 730}
""")
    (tmp_path / "main.tf").write_text('resource "aws_example_service" "server" {}')
    with pytest.raises(ValueError, match="require a regional or distributed catalog"):
        estimate_root_module(tmp_path, FixturePricing(), specs=load_specs(path))
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--specs-file", str(path)])
    assert result.exit_code == 2
    assert "requires --pricing-source" in result.output


def test_declarative_specs_query_real_sqlite_shards_and_reject_ambiguous_products(tmp_path, monkeypatch):
    shards = {}
    for region, price, duplicate in (("eu-central-1", "0.10", False), ("us-west-2", "0.08", True)):
        products = {}
        terms = {}
        for sku in (["sku1", "sku2"] if duplicate else ["sku1"]):
            products[sku] = {
                "sku": sku, "productFamily": "Compute",
                "attributes": {"regionCode": region, "instanceType": "large", "usagetype": "InstanceHours"},
            }
            terms[sku] = {"term": {
                "effectiveDate": "2026-01-01",
                "priceDimensions": {"hour": {
                    "unit": "Hrs", "beginRange": "0", "endRange": "Inf",
                    "pricePerUnit": {"USD": price},
                }},
            }}
        raw = tmp_path / f"{region}.json"
        database = tmp_path / f"{region}.sqlite3"
        raw.write_text(json.dumps({
            "offerCode": "ExampleService", "publicationDate": "2026-01-01",
            "products": products, "terms": {"OnDemand": terms},
        }))
        OfferCatalog._build_database(raw, database, "ExampleService", region)
        shards[region] = database
    catalog = OfferCatalog(cache_dir=tmp_path, offline=True)
    def fetch(service, region):
        if region not in shards:
            raise OfferCatalogError(f"No catalog shard for {service}/{region}.")
        return shards[region], {"publicationDate": "2026-01-01"}

    monkeypatch.setattr(catalog, "fetch", fetch)
    spec = tmp_path / "spec.yaml"
    spec.write_text("""
version: 1
resources:
  aws_example_service:
    components:
      - name: compute
        service_code: ExampleService
        product_family: Compute
        filters: {instanceType: {attribute: instance_type}}
        usage_type_suffix: InstanceHours
        unit: Hrs
        quantity: {attribute: size}
""")
    (tmp_path / "main.tf").write_text("""
        provider "aws" { region = "eu-central-1" }
        provider "aws" { alias = "west" region = "us-west-2" }
        provider "aws" { alias = "missing" region = "ap-south-1" }
        resource "aws_example_service" "east" { instance_type = "large" size = 100 count = 2 }
        resource "aws_example_service" "west" { provider = aws.west instance_type = "large" size = 100 }
        resource "aws_example_service" "unknown" { instance_type = "large" size = var.size }
        resource "aws_example_service" "missing" { provider = aws.missing instance_type = "large" size = 100 }
    """)
    rows = {row["address"]: row for row in estimate_root_module(
        tmp_path, FixturePricing(), specs=load_specs(spec), usage_catalog=catalog,
        compare_regions=("us-west-2", "ap-south-1"),
    )["resources"]}
    assert rows["aws_example_service.east"]["monthly_usd"] == 20
    alternatives = rows["aws_example_service.east"]["region_comparisons"]
    assert "exactly one" in alternatives[0]["reason"]
    assert "No catalog shard" in alternatives[1]["reason"]
    assert rows["aws_example_service.west"]["monthly_usd"] is None
    assert "exactly one" in rows["aws_example_service.west"]["reason"]
    assert "quantity is not a resolved" in rows["aws_example_service.unknown"]["reason"]
    assert "No catalog shard" in rows["aws_example_service.missing"]["reason"]


def test_local_modules_resolve_inputs_defaults_and_provider_alias(tmp_path):
    module = tmp_path / "modules" / "worker"
    module.mkdir(parents=True)
    (module / "main.tf").write_text("""
        variable "instance_type" { default = "t3.small" }
        resource "aws_instance" "worker" { instance_type = var.instance_type count = 2 }
    """)
    (tmp_path / "main.tf").write_text("""
        provider "aws" { alias = "west" region = "us-west-2" }
        module "worker" {
          source = "./modules/worker"
          instance_type = "t3.micro"
          providers = { aws = aws.west }
        }
    """)
    result = estimate_root_module(tmp_path, FixturePricing())
    row = result["resources"][0]
    assert row["address"] == "module.worker.aws_instance.worker"
    assert (row["region"], row["monthly_usd"]) == ("us-west-2", 146.0)
    assert row["recommendations"][0]["alternative_monthly_usd"] == 116.8
    assert row["recommendations"][0]["catalog_pricing"]["quantity"] == 1460


def test_static_region_comparisons_use_same_components_and_preserve_unknowns(tmp_path):
    class RegionalPricing(FixturePricing):
        def on_demand_hourly_quote(self, instance_type, region):
            rates = {"eu-central-1": 0.1, "us-west-2": 0.08}
            if region not in rates:
                return None
            return CatalogPrice(rates[region], "USD", "Hrs", "2026-01-01", "test", region)

    (tmp_path / "main.tf").write_text("""
        resource "aws_instance" "server" { instance_type = "t3.micro" count = 2 }
        resource "aws_instance" "unknown" { instance_type = var.type }
    """)
    rows = {r["address"]: r for r in estimate_root_module(
        tmp_path, RegionalPricing(),
        compare_regions=("eu-central-1", "us-west-2", "ap-south-1"),
    )["resources"]}
    row = rows["aws_instance.server"]
    assert row["monthly_usd"] == 146
    west, missing = row["region_comparisons"]
    assert (west["region"], west["monthly_usd"], west["difference_usd"]) == ("us-west-2", 116.8, -29.2)
    assert west["catalog_pricing"]["quantity"] == 1460
    assert "migration" in west["reason"]
    assert missing["monthly_usd"] is None
    assert "No comparable" in missing["reason"]
    assert rows["aws_instance.unknown"]["monthly_usd"] is None
    with pytest.raises(ValueError, match="unique"):
        estimate_root_module(tmp_path, RegionalPricing(), compare_regions=("us-west-2", "us-west-2"))
    with pytest.raises(ValueError, match="valid AWS region"):
        estimate_root_module(tmp_path, RegionalPricing(), compare_regions=("not-a-region",))


def test_static_region_comparison_cli_displays_source_and_alternative(tmp_path, monkeypatch):
    class RegionalPricing(FixturePricing):
        pricing_errors = set()

        def on_demand_hourly_quote(self, instance_type, region):
            rates = {"eu-central-1": 0.1, "us-west-2": 0.08}
            return CatalogPrice(rates[region], "USD", "Hrs", "2026-01-01", "test", region)

    (tmp_path / "main.tf").write_text(
        'resource "aws_instance" "server" { instance_type = "t3.micro" count = 2 }'
    )
    monkeypatch.setattr("optimizemycosts.cli._create_pricing", lambda *args, **kwargs: RegionalPricing())
    output = StringIO()
    monkeypatch.setattr("optimizemycosts.cli.console", Console(file=output, width=200))
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--compare-region", "us-west-2"])
    assert result.exit_code == 0, result.output
    assert "$146.00" in output.getvalue()
    assert "$116.80" in output.getvalue()


def test_usage_region_comparison_uses_explicit_quantity_and_each_regions_tiers(tmp_path):
    class Catalog:
        def prices(self, service, region, **kwargs):
            price = {"eu-central-1": "0.05", "us-west-2": "0.03"}[region]
            return {
                "products": [{
                    "product": {
                        "sku": region, "productFamily": "Storage",
                        "attributes": {**kwargs["attributes"], "usagetype": "TimedStorage-ByteHrs"},
                    },
                    "terms": {"OnDemand": {"term": {
                        "effectiveDate": "2026-01-01",
                        "priceDimensions": {
                            "first": {"unit": "GB-Mo", "beginRange": "0", "endRange": "100", "pricePerUnit": {"USD": "0"}},
                            "rest": {"unit": "GB-Mo", "beginRange": "100", "endRange": "Inf", "pricePerUnit": {"USD": price}},
                        },
                    }}},
                }],
                "next_offset": None, "publication_date": "2026-01-01", "warnings": [],
            }

    (tmp_path / "main.tf").write_text('resource "aws_s3_bucket" "data" {}')
    row = estimate_root_module(
        tmp_path, FixturePricing(), usage={"aws_s3_bucket.data": {"standard_storage_gb_month": Decimal(150)}},
        usage_catalog=Catalog(), compare_regions=("us-west-2",),
    )["resources"][0]
    assert row["monthly_usd"] == 2.5
    comparison = row["region_comparisons"][0]
    assert (comparison["monthly_usd"], comparison["difference_usd"]) == (1.5, -1.0)
    assert "shared tiers" in comparison["reason"]


def test_gp2_recommendation_uses_regional_gp3_price_and_resource_count(tmp_path):
    class StoragePricing(FixturePricing):
        def ebs_storage_quote(self, volume_type, region):
            assert region == "us-west-2"
            amount = {"gp2": 0.10, "gp3": 0.08}.get(volume_type)
            return CatalogPrice(amount, "USD", "GB-Mo", "2026-01-01", "test", volume_type)

        def ebs_storage_monthly(self, volume_type, size, region, *, iops=None, throughput=None):
            quote = self.ebs_storage_quote(volume_type, region)
            return quote.amount * size

    (tmp_path / "main.tf").write_text("""
        provider "aws" { region = "us-west-2" }
        resource "aws_ebs_volume" "data" { type = "gp2" size = 100 count = 2 }
    """)
    row = estimate_root_module(tmp_path, StoragePricing())["resources"][0]
    assert row["monthly_usd"] == 20
    recommendation = row["recommendations"][0]
    assert recommendation["alternative"] == "gp3"
    assert recommendation["alternative_monthly_usd"] == 16
    assert recommendation["catalog_pricing"]["quantity"] == 200
    assert "verify IOPS" in recommendation["limitations"]


def test_gp2_recommendation_requires_cheaper_available_gp3_price(tmp_path):
    class StoragePricing(FixturePricing):
        gp3_amount = None

        def ebs_storage_quote(self, volume_type, region):
            amount = 0.10 if volume_type == "gp2" else self.gp3_amount
            return None if amount is None else CatalogPrice(
                amount, "USD", "GB-Mo", "2026-01-01", "test", volume_type
            )

        def ebs_storage_monthly(self, volume_type, size, region, *, iops=None, throughput=None):
            quote = self.ebs_storage_quote(volume_type, region)
            return None if quote is None else quote.amount * size

    (tmp_path / "main.tf").write_text('resource "aws_ebs_volume" "data" { type = "gp2" size = 100 }')
    pricing = StoragePricing()
    for gp3_amount in (None, 0.10, 0.12):
        pricing.gp3_amount = gp3_amount
        row = estimate_root_module(tmp_path, pricing)["resources"][0]
        assert row["monthly_usd"] == 10
        assert "recommendations" not in row


def test_terragrunt_units_resolve_local_sources_inherited_inputs_and_locals(tmp_path):
    module = tmp_path / "modules" / "worker"
    module.mkdir(parents=True)
    (module / "main.tf").write_text("""
        variable "instance_type" { type = string }
        variable "region" { type = string }
        provider "aws" { region = var.region }
        resource "aws_instance" "worker" { instance_type = var.instance_type }
    """)
    live = tmp_path / "live"
    live.mkdir()
    (live / "root.hcl").write_text('inputs = { region = "us-east-1" }')
    for name, size in (("app", "t3.micro"), ("jobs", "t3.small")):
        unit = live / name
        unit.mkdir()
        (unit / "terragrunt.hcl").write_text(f"""
            include "root" {{ path = find_in_parent_folders("root.hcl") }}
            terraform {{ source = "../../modules/worker" }}
            locals {{ selected = "{size}" }}
            inputs = {{ instance_type = local.selected }}
        """)
    result = estimate_root_module(live, FixturePricing())
    rows = {r["address"]: r for r in result["resources"]}
    assert rows["app::aws_instance.worker"]["monthly_usd"] == 73.0
    assert rows["jobs::aws_instance.worker"]["monthly_usd"] == 146.0
    assert all(row["region"] == "us-east-1" for row in rows.values())


def test_terragrunt_real_world_layout_deep_merge_yaml_inputs_skip_and_hook_copy(tmp_path):
    # Mirrors a production layout: skipped root, env.hcl reading YAML, deep includes,
    # get_terragrunt_dir() source and a before_hook that copies shared modules.
    (tmp_path / ".git").mkdir()
    shared = tmp_path / "modules" / "worker"
    shared.mkdir(parents=True)
    (shared / "main.tf").write_text("""
        variable "instance_type" { type = string }
        variable "tags" { type = map(string) }
        resource "aws_instance" "worker" { instance_type = var.instance_type }
    """)
    layer = tmp_path / "terraform" / "layer1"
    layer.mkdir(parents=True)
    (layer / "main.tf").write_text("""
        variable "instance_type" { type = string }
        variable "tags" { type = map(string) }
        provider "aws" { region = "us-east-1" }
        module "worker" {
          source        = "./modules/worker"
          instance_type = var.instance_type
          tags          = var.tags
        }
    """)
    env = tmp_path / "live" / "us-east-1"
    unit = env / "app"
    unit.mkdir(parents=True)
    (env / "terragrunt.hcl").write_text('skip = true\nlocals { bucket = get_env("BUCKET") }')
    (env / "region.yaml").write_text("tags:\n  region: us-east-1\n")
    (env / "env.yaml").write_text("instance_type: t3.small\ntags:\n  env: prod\n")
    (env / "env.hcl").write_text("""
        locals {
          values = merge(yamldecode(file(find_in_parent_folders("region.yaml"))), yamldecode(file("env.yaml")))
        }
        inputs = local.values
    """)
    (unit / "terragrunt.hcl").write_text("""
        include "root" {
          path           = find_in_parent_folders()
          merge_strategy = "deep"
        }
        include "env" {
          path           = find_in_parent_folders("env.hcl")
          merge_strategy = "deep"
        }
        terraform {
          source = "${get_terragrunt_dir()}/../../../terraform//layer1"
          before_hook "copy" {
            commands = ["init", "plan"]
            execute  = ["cp", "-rf", "${get_repo_root()}/modules", "."]
          }
        }
        inputs = { instance_type = "t3.micro" }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    # The skipped root is not a unit; the child input overrides the YAML value.
    assert set(rows) == {"live/us-east-1/app::module.worker.aws_instance.worker"}
    assert rows["live/us-east-1/app::module.worker.aws_instance.worker"]["monthly_usd"] == 73.0


def test_conditional_and_length_counts_resolve_only_with_literal_inputs(tmp_path):
    (tmp_path / "main.tf").write_text("""
        variable "create" { default = true }
        variable "skip" { default = false }
        variable "azs" { default = ["a", "b", "c"] }
        variable "flag_text" { default = "true" }
        resource "aws_instance" "on" {
          count         = var.create == true ? 1 : 0
          instance_type = "t3.micro"
        }
        resource "aws_instance" "off" {
          count         = (var.create && var.skip) ? 1 : 0
          instance_type = "t3.micro"
        }
        resource "aws_instance" "per_az" {
          count         = length(var.azs) > 2 ? length(var.azs) : 1
          instance_type = "t3.micro"
        }
        resource "aws_instance" "typed" {
          count         = var.flag_text == true ? 1 : 0
          instance_type = "t3.micro"
        }
        resource "aws_instance" "unknown" {
          count         = var.missing ? 1 : 0
          instance_type = "t3.micro"
        }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["aws_instance.on"]["monthly_usd"] == 73.0
    assert rows["aws_instance.off"]["status"] == "not-created"
    assert rows["aws_instance.per_az"]["monthly_usd"] == 219.0
    # "true" == true depends on the variable type in HCL, so it is never guessed.
    assert rows["aws_instance.typed"]["monthly_usd"] is None
    assert rows["aws_instance.unknown"]["monthly_usd"] is None


def test_static_string_interpolation_resolves_counts_and_preserves_unknowns(tmp_path):
    (tmp_path / "main.tf").write_text("""
        locals {
          domain      = "example.com."
          domain_name = trimsuffix(local.domain, ".")
        }
        resource "aws_instance" "known" {
          count         = length(distinct(["a.${local.domain_name}", "b.${local.domain_name}"]))
          instance_type = "t3.micro"
        }
        resource "aws_instance" "unknown" {
          count         = length(["${var.missing}"])
          instance_type = "t3.micro"
        }
    """)
    rows = {row["address"]: row for row in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["aws_instance.known"]["monthly_usd"] == 146.0
    assert rows["aws_instance.unknown"]["monthly_usd"] is None


def test_hcl_comments_in_locals_and_null_resource_region_follow_terraform(tmp_path):
    # terraform-aws-modules style: commented locals and provider v6 `region = var.region` (null).
    (tmp_path / "main.tf").write_text("""
        provider "aws" { region = "eu-west-1" }
        variable "region" { default = null }
        locals {
          # a comment python-hcl2 reports as a key
          create = true # inline comment
          len    = max(length(["a", "b"]), 0)
        }
        resource "aws_instance" "this" {
          count         = local.create ? local.len : 0
          region        = var.region
          instance_type = "t3.micro"
        }
    """)
    rows = estimate_root_module(tmp_path, FixturePricing())["resources"]
    assert [(r["address"], r["region"], r["monthly_usd"]) for r in rows] == [
        ("aws_instance.this", "eu-west-1", 146.0),
    ]


def test_dynamic_blocks_block_pricing_only_when_they_can_change_the_price(tmp_path):
    (tmp_path / "main.tf").write_text("""
        variable "spot" { default = false }
        resource "aws_instance" "neutral" {
          instance_type = "t3.micro"
          dynamic "timeouts" {
            for_each = [1]
            content { create = "10m" }
          }
        }
        resource "aws_instance" "empty" {
          instance_type = "t3.micro"
          dynamic "instance_market_options" {
            for_each = var.spot ? [1] : []
            content { market_type = "spot" }
          }
        }
        resource "aws_instance" "priced" {
          instance_type = "t3.micro"
          dynamic "instance_market_options" {
            for_each = [1]
            content { market_type = "spot" }
          }
        }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["aws_instance.neutral"]["monthly_usd"] == 73.0
    assert rows["aws_instance.empty"]["monthly_usd"] == 73.0
    assert rows["aws_instance.priced"]["monthly_usd"] is None
    assert "instance_market_options" in rows["aws_instance.priced"]["reason"]


def test_free_resource_families_and_conditional_free_types(tmp_path):
    (tmp_path / "main.tf").write_text("""
        resource "aws_security_group_rule" "r" {}
        resource "aws_lb_target_group" "t" {}
        resource "aws_appautoscaling_policy" "p" {}
        resource "aws_ssm_parameter" "standard" { value = "x" }
        resource "aws_ssm_parameter" "advanced" { tier = "Advanced" }
        resource "aws_ssm_parameter" "dynamic" { tier = var.tier }
        resource "aws_codedeploy_deployment_group" "ecs" { ecs_service { cluster_name = "c" } }
        resource "aws_codedeploy_deployment_group" "onprem" { on_premises_instance_tag_filter { key = "k" } }
        resource "aws_cloudwatch_log_metric_filter" "m" {}
        resource "aws_s3_bucket_public_access_block" "b" {}
        resource "aws_lambda_permission" "l" {}
        resource "aws_lambda_event_source_mapping" "default" {}
        resource "aws_lambda_event_source_mapping" "provisioned" { provisioned_poller_config { minimum_pollers = 1 } }
        resource "aws_s3_bucket_lifecycle_configuration" "lc" {}
        resource "aws_ec2_tag" "tag" {}
        resource "aws_eks_access_entry" "access" {}
        resource "aws_eks_pod_identity_association" "pod" {}
        resource "aws_eks_access_policy_association" "policy" {}
        resource "aws_cloudwatch_event_bus" "bus" {}
        resource "aws_cloudwatch_event_connection" "connection" {}
        resource "aws_cloudwatch_event_api_destination" "destination" {}
        resource "aws_scheduler_schedule_group" "group" {}
        resource "aws_acm_certificate_validation" "validation" {}
        resource "aws_acm_certificate" "public" { domain_name = "a.example.com" }
        resource "aws_acm_certificate" "private" { certificate_authority_arn = "arn:aws:acm-pca:x" }
        resource "aws_api_gateway_stage" "uncached" {}
        resource "aws_api_gateway_stage" "cached" { cache_cluster_enabled = true }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    for address in (
        "aws_security_group_rule.r", "aws_lb_target_group.t", "aws_appautoscaling_policy.p",
        "aws_ssm_parameter.standard", "aws_codedeploy_deployment_group.ecs",
        "aws_s3_bucket_public_access_block.b", "aws_lambda_permission.l", "aws_lambda_event_source_mapping.default",
        "aws_ec2_tag.tag", "aws_eks_access_entry.access",
        "aws_eks_pod_identity_association.pod", "aws_eks_access_policy_association.policy",
        "aws_cloudwatch_event_connection.connection", "aws_acm_certificate.public",
        "aws_scheduler_schedule_group.group",
        "aws_acm_certificate_validation.validation",
        "aws_api_gateway_stage.uncached",
    ):
        assert rows[address]["status"] == "no-direct-charge", address
        assert rows[address]["documentation_url"].startswith("https://aws.amazon.com/")
    assert rows["aws_api_gateway_stage.cached"]["status"] == "unknown"
    for address in (
        "aws_ssm_parameter.advanced", "aws_ssm_parameter.dynamic",
        "aws_codedeploy_deployment_group.onprem", "aws_cloudwatch_log_metric_filter.m",
        "aws_cloudwatch_event_bus.bus", "aws_cloudwatch_event_api_destination.destination",
        "aws_acm_certificate.private",
        "aws_lambda_event_source_mapping.provisioned", "aws_s3_bucket_lifecycle_configuration.lc",
    ):
        assert rows[address]["status"] == "unknown" and rows[address]["monthly_usd"] is None, address
    # Usage-based types say which billed dimension is missing instead of "not supported".
    assert "custom metrics" in rows["aws_cloudwatch_log_metric_filter.m"]["reason"]
    assert "transition requests" in rows["aws_s3_bucket_lifecycle_configuration.lc"]["reason"]


def test_terragrunt_function_evaluator_never_reads_outside_the_scanned_root(tmp_path):
    from optimizemycosts.scanner.static_modules import _Unresolved, _deep_merge, _evaluate_terragrunt_expression

    outside = tmp_path / "secret.yaml"
    outside.write_text("token: sentinel-secret-value\n")
    root = tmp_path / "repo"
    root.mkdir()
    with pytest.raises(_Unresolved):
        _evaluate_terragrunt_expression('${yamldecode(file("../secret.yaml"))}', root, root, root)
    with pytest.raises(_Unresolved):
        _evaluate_terragrunt_expression('${yamldecode(file("${local.x}"))}', root, root, root)
    with pytest.raises(_Unresolved):
        _evaluate_terragrunt_expression('${get_env("HOME")}', root, root, root)
    (root / "data.txt").write_text("a: 1")
    with pytest.raises(_Unresolved):
        _evaluate_terragrunt_expression('${yamldecode(file("data.txt"))}', root, root, root)
    assert _deep_merge({"a": {"x": 1}, "l": [1]}, {"a": {"y": 2}, "l": [2], "s": 3}) == {
        "a": {"x": 1, "y": 2}, "l": [1, 2], "s": 3,
    }


def test_terragrunt_multiple_shallow_includes_apply_order_and_child_overrides(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text("""
        variable "instance_type" { type = string }
        variable "region" { type = string }
        provider "aws" { region = var.region }
        resource "aws_instance" "worker" { instance_type = var.instance_type }
    """)
    (tmp_path / "first.hcl").write_text('inputs = { region = "us-west-2", instance_type = "t3.micro" }')
    (tmp_path / "second.hcl").write_text('inputs = { region = "us-east-1", instance_type = "t3.small" }')
    unit = tmp_path / "unit"
    unit.mkdir()
    unit_file = unit / "terragrunt.hcl"
    unit_file.write_text("""
        include "first" { path = "../first.hcl" }
        include "second" { path = "../second.hcl" }
        terraform { source = "../module" }
    """)
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert (row["region"], row["monthly_usd"]) == ("us-east-1", 146.0)
    with unit_file.open("a") as stream:
        stream.write('\ninputs = { instance_type = "t3.micro" }\n')
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert (row["region"], row["monthly_usd"]) == ("us-east-1", 73.0)
    unit_file.write_text("""
        include "first" { path = "../first.hcl" }
        include "first" { path = "../second.hcl" }
        terraform { source = "../module" }
    """)
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["monthly_usd"] is None and "labels are ambiguous" in row["reason"]
    unit_file.write_text("""
        include "first" { path = "../first.hcl" }
        include "second" { path = "../second.hcl" merge_strategy = "unknown_strategy" }
        terraform { source = "../module" }
    """)
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["monthly_usd"] is None and "merge strategy" in row["reason"]


def test_static_nat_prices_only_known_public_zonal_gateways(tmp_path):
    class Pricing(FixturePricing):
        def nat_gateway_hourly_quote(self, region):
            return CatalogPrice(0.045, "USD", "Hrs", "2026-11-01", "NAT hourly", "nat-hourly")

    (tmp_path / "main.tf").write_text("""
        resource "aws_nat_gateway" "zonal" {}
        resource "aws_nat_gateway" "regional" { availability_mode = "regional" }
        resource "aws_nat_gateway" "dynamic" { availability_mode = var.mode }
        resource "aws_nat_gateway" "private" { connectivity_type = "private" }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, Pricing())["resources"]}
    assert rows["aws_nat_gateway.zonal"]["monthly_usd"] == 32.85
    for name in ("regional", "dynamic", "private"):
        assert rows[f"aws_nat_gateway.{name}"]["monthly_usd"] is None


def test_static_ecs_fargate_service_uses_task_size_through_tostring_and_rejects_unknowns(tmp_path):
    calls = []

    class Pricing(FixturePricing):
        def fargate_hourly_quote(self, cpu_units, memory_mib, architecture="X86_64", region=None):
            calls.append((cpu_units, memory_mib, architecture, region))
            return CatalogPrice(0.014195, "USD", "Hrs", "2026-11-01", "Fargate", "fargate-sku")

    (tmp_path / "main.tf").write_text("""
        variable "cpu" { default = 256 }
        variable "memory" { default = 512 }
        variable "tasks" { default = 2 }
        resource "aws_ecs_task_definition" "app" {
          family = "app"
          cpu    = tostring(var.cpu)
          memory = tostring(var.memory)
          requires_compatibilities = ["FARGATE"]
        }
        resource "aws_ecs_service" "app" {
          launch_type     = "FARGATE"
          desired_count   = var.tasks
          task_definition = aws_ecs_task_definition.app.arn
        }
        resource "aws_ecs_service" "ec2" {
          launch_type     = "EC2"
          desired_count   = 1
          task_definition = aws_ecs_task_definition.app.arn
        }
        resource "aws_ecs_service" "unresolved" {
          launch_type     = "FARGATE"
          desired_count   = var.missing
          task_definition = aws_ecs_task_definition.app.arn
        }
        resource "aws_ecs_service" "external" {
          launch_type     = "FARGATE"
          desired_count   = 1
          task_definition = var.task_arn
        }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, Pricing())["resources"]}
    assert rows["aws_ecs_service.app"]["monthly_usd"] == 20.72
    assert rows["aws_ecs_service.app"]["status"] == "partial"
    # The estimate uses the x86 rate; the ARM64 quote is only the recommendation's comparison, and an
    # equal price produces no recommendation.
    assert calls == [(256, 512, "X86_64", "eu-central-1"), (256, 512, "ARM64", "eu-central-1")]
    assert "recommendations" not in rows["aws_ecs_service.app"]
    for name in ("ec2", "unresolved", "external"):
        assert rows[f"aws_ecs_service.{name}"]["monthly_usd"] is None


def test_static_ebs_uses_aws_example_rate_and_rejects_unmodeled_performance(tmp_path):
    class Pricing(PublicCatalogPricing):
        def ebs_storage_quote(self, volume_type, region=None):
            return CatalogPrice(0.10, "USD", "GB-Mo", "2026-11-30", "AWS gp2 example", "gp2")

    (tmp_path / "main.tf").write_text("""
        resource "aws_ebs_volume" "example" { availability_zone = "us-east-1a" type = "gp2" size = 2000 }
        resource "aws_ebs_volume" "extra" { availability_zone = "us-east-1a" type = "gp3" size = 2000 iops = 10000 throughput = 500 }
    """)
    rows = {r["address"]: r for r in estimate_root_module(
        tmp_path, Pricing(region="us-east-1", offline=True),
    )["resources"]}
    assert rows["aws_ebs_volume.example"]["monthly_usd"] == 200
    assert rows["aws_ebs_volume.extra"]["monthly_usd"] is not None
    assert rows["aws_ebs_volume.extra"]["monthly_usd"] > 200


def test_terragrunt_example_regression_and_generated_directories_are_skipped(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "terragrunt"
    shutil.copytree(fixture, tmp_path / "example")
    live = tmp_path / "example" / "live"
    for dirname in (".terragrunt-cache", ".terraform", ".git"):
        directory = live / dirname / "nested"
        directory.mkdir(parents=True)
        (directory / "terragrunt.hcl").write_text('terraform { source = "./missing" }')
    result = estimate_root_module(live, FixturePricing())
    rows = {row["address"]: row for row in result["resources"]}
    assert len(rows) == 10
    for unit, amount in (("dev", 73.0), ("stage", 146.0)):
        worker = rows[f"{unit}::aws_instance.server"]
        assert (worker["status"], worker["monthly_usd"], worker["region"], worker["region_source"]) == (
            "partial", amount, "us-east-1", "provider"
        )
        network = rows[f"{unit}::aws_vpc.network"]
        assert network["status"] == "no-direct-charge" and network["monthly_usd"] == 0
        subnet = rows[f"{unit}::aws_subnet.dynamic"]
        # A free resource costs nothing for any for_each, so an unresolved one is not unknown.
        assert subnet["status"] == "no-direct-charge" and subnet["monthly_usd"] == 0
        logs = rows[f"{unit}::aws_cloudwatch_log_group.logs"]
        assert logs["status"] == "unknown" and "Usage quantities are unknown" in logs["reason"]
        ecs = rows[f"{unit}::aws_ecs_service.app"]
        assert ecs["status"] == "unknown" and ecs["monthly_usd"] is None
        assert "FARGATE" in ecs["reason"]


def test_unresolved_module_input_and_remote_source_are_never_guessed(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text("""
        variable "instance_type" { default = "t3.micro" }
        resource "aws_instance" "worker" { instance_type = var.instance_type }
    """)
    (tmp_path / "main.tf").write_text("""
        module "local" { source = "./module" instance_type = var.unknown }
        module "remote" { source = "git::https://example.invalid/module.git" }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["module.local.aws_instance.worker"]["monthly_usd"] is None
    assert rows["module.remote"]["monthly_usd"] is None
    assert "source" in rows["module.remote"]["reason"].lower()


def _write_installed_module(root, key, source, version, body):
    directory = root / ".terraform" / "modules" / key
    directory.mkdir(parents=True)
    (directory / "main.tf").write_text(body)
    manifest = root / ".terraform" / "modules" / "modules.json"
    entries = json.loads(manifest.read_text())["Modules"] if manifest.exists() else [{"Key": "", "Source": "", "Dir": "."}]
    entries.append({"Key": key, "Source": source, "Version": version, "Dir": f".terraform/modules/{key}"})
    manifest.write_text(json.dumps({"Modules": entries}))


def test_terraform_init_module_cache_resolves_matching_registry_and_git_modules(tmp_path):
    worker = 'variable "size" {}\nresource "aws_instance" "this" { instance_type = var.size }'
    _write_installed_module(tmp_path, "registry", "registry.terraform.io/acme/worker/aws", "1.2.0", worker)
    _write_installed_module(tmp_path, "git", "git::https://example.invalid/w.git?ref=v1", None, worker)
    _write_installed_module(tmp_path, "stale", "registry.terraform.io/acme/worker/aws", "1.0.0", worker)
    _write_installed_module(tmp_path, "moved", "registry.terraform.io/acme/other/aws", "1.0.0", worker)
    (tmp_path / "main.tf").write_text("""
        module "registry" {
          source  = "acme/worker/aws"
          version = "~> 1.2"
          size    = "t3.micro"
        }
        module "git" {
          source = "git::https://example.invalid/w.git?ref=v1"
          size   = "t3.small"
        }
        module "stale" {
          source  = "acme/worker/aws"
          version = "1.2.0"
          size    = "t3.micro"
        }
        module "moved" {
          source = "acme/worker/aws"
          size   = "t3.micro"
        }
        module "missing" { source = "acme/absent/aws" }
    """)
    result = estimate_root_module(tmp_path, FixturePricing())
    rows = {r["address"]: r for r in result["resources"]}
    assert rows["module.registry.aws_instance.this"]["monthly_usd"] == 73.0
    assert rows["module.git.aws_instance.this"]["monthly_usd"] == 146.0
    assert "different version" in rows["module.stale"]["reason"]
    assert "different source" in rows["module.moved"]["reason"]
    assert "run terraform init" in rows["module.missing"]["reason"]
    assert any(".terraform/modules" in warning for warning in result["warnings"])


def test_terragrunt_cache_is_used_only_for_a_single_matching_remote_download(tmp_path):
    unit = tmp_path / "live" / "app"
    unit.mkdir(parents=True)
    (unit / "terragrunt.hcl").write_text("""
        terraform { source = "git::https://example.invalid/modules.git//worker?ref=v1" }
        generate "provider" {
          path      = "provider.tf"
          if_exists = "overwrite"
          contents  = <<EOF
provider "aws" { region = "us-east-1" }
EOF
        }
        inputs = { size = "t3.micro" }
    """)
    working = unit / ".terragrunt-cache" / "h1" / "h2" / "worker"
    working.mkdir(parents=True)
    (working / "main.tf").write_text('variable "size" {}\nresource "aws_instance" "this" { instance_type = var.size }')
    # The provider file Terragrunt generated is already in the cached working directory.
    (working / "provider.tf").write_text('provider "aws" { region = "us-east-1" }')
    result = estimate_root_module(tmp_path / "live", FixturePricing())
    rows = {r["address"]: r for r in result["resources"]}
    assert rows["app::aws_instance.this"]["monthly_usd"] == 73.0
    assert rows["app::aws_instance.this"]["region"] == "us-east-1"
    assert any(".terragrunt-cache" in warning for warning in result["warnings"])
    stale = unit / ".terragrunt-cache" / "h1" / "old" / "worker"
    stale.mkdir(parents=True)
    (stale / "main.tf").write_text('resource "aws_instance" "this" { instance_type = "t3.small" }')
    row = estimate_root_module(tmp_path / "live", FixturePricing())["resources"][0]
    assert row["monthly_usd"] is None and "Several .terragrunt-cache entries" in row["reason"]


def test_terragrunt_tfr_registry_version_and_dot_subdirectory_are_supported(tmp_path):
    from optimizemycosts.scanner.static_modules import _split_remote_source

    assert _split_remote_source("tfr:///terraform-aws-modules/eks/aws//.?version=20.10.0") == (
        "tfr:///terraform-aws-modules/eks/aws", "", "20.10.0",
    )
    assert _split_remote_source("tfr:///terraform-aws-modules/eks/aws//modules/node?version=20.10.0") == (
        "tfr:///terraform-aws-modules/eks/aws", "modules/node", "20.10.0",
    )
    assert _split_remote_source("git::https://example.invalid/repo.git?version=1.0.0") is None
    assert _split_remote_source("tfr:///terraform-aws-modules/eks/aws//..?version=20.10.0") is None

    unit = tmp_path / "live" / "eks"
    unit.mkdir(parents=True)
    (unit / "terragrunt.hcl").write_text("""
        terraform { source = "tfr:///terraform-aws-modules/eks/aws//.?version=20.10.0" }
    """)
    uncached = estimate_root_module(tmp_path / "live", FixturePricing())
    assert uncached["resources"][0]["unknown_category"] == "remote-module"

    working = unit / ".terragrunt-cache" / "h1" / "h2"
    working.mkdir(parents=True)
    (working / "main.tf").write_text('provider "aws" { region = "us-east-1" }\nresource "aws_instance" "this" { instance_type = "t3.micro" }')
    cached = estimate_root_module(tmp_path / "live", FixturePricing())
    rows = {r["address"]: r for r in cached["resources"]}
    assert rows["eks::aws_instance.this"]["monthly_usd"] == 73.0


def test_explicit_remote_source_map_is_offline_with_exact_and_prefix_entries(
    monkeypatch, tmp_path,
):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text('resource "aws_instance" "worker" { instance_type = "t3.micro" }')
    source = "git::https://example.invalid/repo.git//worker?ref=v1"
    live = tmp_path / "live"
    live.mkdir()
    unit = live / "unit"
    unit.mkdir()
    (unit / "terragrunt.hcl").write_text(f'terraform {{ source = "{source}" }}')
    mapping = tmp_path / "sources.json"
    mapping.write_text(json.dumps({source: "./module"}))

    def unexpected(*args, **kwargs):
        raise AssertionError("Mapped modules must not execute commands or access the network")

    monkeypatch.setattr("subprocess.run", unexpected)
    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", unexpected)
    runner = CliRunner()
    args = ["estimate", str(live), "--offline", "--json"]
    missing = runner.invoke(app, args)
    assert missing.exit_code == 0
    assert json.loads(missing.stdout)["resources"][0]["monthly_usd"] is None
    mapped = runner.invoke(app, [*args, "--module-source-map", str(mapping)])
    assert mapped.exit_code == 0, mapped.output
    report = json.loads(mapped.stdout)
    assert report["resources"][0]["address"] == "unit::aws_instance.worker"
    assert report["resources"][0]["status"] == "partial"
    assert any("ref and version constraints are not verified" in warning for warning in report["warnings"])
    (unit / "terragrunt.hcl").write_text(f'terraform {{ source = "{source.replace("v1", "v2")}" }}')
    unmatched = runner.invoke(app, [*args, "--module-source-map", str(mapping)])
    assert json.loads(unmatched.stdout)["resources"][0]["monthly_usd"] is None
    # A repository prefix maps every //subdirectory and ref of that repository.
    mapping.write_text(json.dumps({"git::https://example.invalid/repo.git": "./repo"}))
    (tmp_path / "repo").mkdir()
    shutil.copytree(module, tmp_path / "repo" / "worker")
    prefixed = runner.invoke(app, [*args, "--module-source-map", str(mapping)])
    assert json.loads(prefixed.stdout)["resources"][0]["status"] == "partial"
    (unit / "terragrunt.hcl").write_text(
        'terraform { source = "git::https://example.invalid/repo.git//../escape?ref=v2" }'
    )
    escaped = runner.invoke(app, [*args, "--module-source-map", str(mapping)])
    assert json.loads(escaped.stdout)["resources"][0]["monthly_usd"] is None

    root = tmp_path / "terraform"
    root.mkdir()
    (root / "main.tf").write_text("""
        module "plain" { source = "example.invalid/team/service" }
        module "versioned" { source = "example.invalid/team/service" version = "1.0.0" }
    """)
    mapping.write_text(json.dumps({"example.invalid/team/service": "./module"}))
    result = runner.invoke(app, ["estimate", str(root), "--offline", "--json",
                                 "--module-source-map", str(mapping)])
    rows = {row["address"]: row for row in json.loads(result.stdout)["resources"]}
    assert rows["module.plain.aws_instance.worker"]["status"] == "partial"
    # Explicit mappings also cover versioned registry modules; the constraint is reported as unverified.
    assert rows["module.versioned.aws_instance.worker"]["status"] == "partial"
    mapping.write_text('{"same":"./module","same":"./module"}')
    invalid = runner.invoke(app, [*args, "--module-source-map", str(mapping)])
    assert invalid.exit_code == 2 and "Duplicate module source mapping" in invalid.output


def test_terragrunt_static_estimate_cli_uses_no_subprocess_or_cloud(monkeypatch, tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text("""
        variable "instance_type" { type = string }
        resource "aws_instance" "worker" { instance_type = var.instance_type }
    """)
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "terragrunt.hcl").write_text("""
        terraform { source = "../module" }
        inputs = { instance_type = "t3.micro" }
    """)

    def unexpected(*args, **kwargs):
        raise AssertionError("Static analysis must not execute Terraform or access the network")

    monkeypatch.setattr("subprocess.run", unexpected)
    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", unexpected)
    result = CliRunner().invoke(app, ["estimate", str(unit), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["resources"][0]["monthly_usd"] is not None
    terminal = CliRunner().invoke(app, ["estimate", str(unit), "--offline"])
    assert terminal.exit_code == 0, terminal.output
    assert "Alternative t4g.micro" in terminal.output


def test_module_and_resource_for_each_keep_distinct_addresses_and_inputs(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text("""
        variable "instance_type" { type = string }
        resource "aws_instance" "worker" {
          for_each = { primary = var.instance_type, other = "t3.small" }
          instance_type = each.value
        }
    """)
    (tmp_path / "main.tf").write_text("""
        module "workers" {
          source = "./module"
          for_each = { app = "t3.micro", jobs = "t3.small" }
          instance_type = each.value
        }
        module "copies" {
          source = "./module"
          count = 2
          instance_type = "t3.micro"
        }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows['module.workers["app"].aws_instance.worker["primary"]']["monthly_usd"] == 73.0
    assert rows['module.workers["jobs"].aws_instance.worker["primary"]']["monthly_usd"] == 146.0
    assert rows['module.copies[1].aws_instance.worker["other"]']["monthly_usd"] == 146.0
    assert len(rows) == 8
    usage_file = tmp_path / "usage.json"
    address = 'unit::module.workers["app"].aws_s3_bucket.data["primary"]'
    usage_file.write_text(json.dumps({address: {"standard_storage_gb_month": 3}}))
    assert address in load_usage(usage_file)


def test_tfvars_lexical_precedence_across_json_and_hcl(tmp_path):
    (tmp_path / "main.tf").write_text("""
        variable "instance_type" { default = "t3.small" }
        resource "aws_instance" "worker" { instance_type = var.instance_type }
    """)
    (tmp_path / "a.auto.tfvars.json").write_text('{"instance_type":"t3.small"}')
    (tmp_path / "z.auto.tfvars").write_text('instance_type = "t3.micro"')
    row = estimate_root_module(tmp_path, FixturePricing())["resources"][0]
    assert row["monthly_usd"] == 73.0


def test_legacy_terragrunt_include_and_unresolved_provider(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text("""
        variable "region" { type = string }
        provider "aws" { region = var.region }
        resource "aws_instance" "worker" { instance_type = "t3.micro" }
    """)
    (tmp_path / "root.hcl").write_text('inputs = { region = "us-west-2" }')
    unit = tmp_path / "unit"
    unit.mkdir()
    unit_file = unit / "terragrunt.hcl"
    unit_file.write_text("""
        include { path = find_in_parent_folders("root.hcl") }
        terraform { source = "../module" }
    """)
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["region"] == "us-west-2"
    unit_file.write_text("""
        include { path = find_in_parent_folders("missing.hcl") }
        terraform { source = "../module" }
    """)
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["monthly_usd"] is None
    assert "include" in row["reason"].lower()


def test_terragrunt_unit_without_source_uses_its_local_terraform(tmp_path):
    (tmp_path / "root.hcl").write_text('inputs = { region = "us-west-2" }')
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "main.tf").write_text("""
        variable "instance_type" { type = string }
        variable "region" { type = string }
        variable "subnet_id" { type = string }
        provider "aws" { region = var.region }
        resource "aws_instance" "worker" {
          instance_type = var.instance_type
          subnet_id = var.subnet_id
        }
    """)
    (unit / "terragrunt.hcl").write_text("""
        include "root" { path = find_in_parent_folders("root.hcl") }
        inputs = { instance_type = "t3.micro", subnet_id = dependency.vpc.outputs.subnet_id }
    """)
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["address"] == "aws_instance.worker"
    assert row["region"] == "us-west-2"
    assert row["status"] == "partial"
    assert row["monthly_usd"] == 73.0

    (tmp_path / "root.hcl").write_text('terraform { source = "../other" }')
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["monthly_usd"] is None
    assert "source is not available locally" in row["reason"]


def test_generated_file_collision_and_override_are_not_priced(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text('resource "aws_instance" "worker" { instance_type = "t3.micro" }')
    (module / "provider.tf").write_text('provider "aws" { region = "us-west-2" }')
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "terragrunt.hcl").write_text("""
        terraform { source = "../module" }
        generate "provider" {
          path = "provider.tf"
          if_exists = "overwrite"
          contents = <<EOF
provider "aws" { region = "us-east-1" }
EOF
        }
    """)
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["monthly_usd"] is None
    assert "collide" in row["reason"]
    (module / "override.tf").write_text('provider "aws" { region = "us-east-1" }')
    row = estimate_root_module(module, FixturePricing())["resources"][0]
    assert row["monthly_usd"] is None
    assert "override" in row["reason"]


def test_unresolved_for_each_and_module_provider_do_not_guess(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text('resource "aws_instance" "worker" { instance_type = "t3.micro" }')
    (tmp_path / "main.tf").write_text("""
        module "worker" { source = "./module" providers = { aws = aws.missing } }
        resource "aws_instance" "dynamic" { for_each = var.unknown instance_type = "t3.micro" }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["module.worker.aws_instance.worker"]["monthly_usd"] is None
    assert rows["aws_instance.dynamic"]["monthly_usd"] is None


def test_generated_provider_and_nested_units_are_resolved(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text('resource "aws_instance" "worker" { instance_type = "t3.micro" }')
    (tmp_path / "main.tf").write_text('resource "aws_instance" "root" { instance_type = "t3.small" }')
    unit = tmp_path / "live" / "app"
    unit.mkdir(parents=True)
    (unit / "terragrunt.hcl").write_text("""
        terraform { source = "../../module" }
        generate "provider" {
          path = "provider.tf"
          if_exists = "overwrite_terragrunt"
          contents = <<EOF
provider "aws" { region = "us-east-1" }
EOF
        }
    """)
    result = estimate_root_module(tmp_path, FixturePricing())
    rows = {r["address"]: r for r in result["resources"]}
    assert rows["aws_instance.root"]["region"] == "eu-central-1"
    assert rows["live/app::aws_instance.worker"]["region"] == "us-east-1"
    assert rows["live/app::aws_instance.worker"]["monthly_usd"] == 73.0
    assert result["warnings"]


def test_alternative_requires_cheaper_usd_hourly_catalog_quote(tmp_path):
    (tmp_path / "main.tf").write_text('resource "aws_instance" "worker" { instance_type = "t3.micro" }')

    class OtherQuote(FixturePricing):
        def on_demand_hourly_quote(self, instance_type, region):
            if instance_type == "t4g.micro":
                return CatalogPrice(0.08, "EUR", "Hrs", "2026-01-01", "test", instance_type)
            return super().on_demand_hourly_quote(instance_type, region)

    row = estimate_root_module(tmp_path, OtherQuote())["resources"][0]
    assert row["monthly_usd"] == 73.0
    assert "recommendations" not in row

    class MoreExpensive(FixturePricing):
        def on_demand_hourly_quote(self, instance_type, region):
            if instance_type == "t4g.micro":
                return CatalogPrice(0.2, "USD", "Hrs", "2026-01-01", "test", instance_type)
            return super().on_demand_hourly_quote(instance_type, region)

    row = estimate_root_module(tmp_path, MoreExpensive())["resources"][0]
    assert "recommendations" not in row


def test_cyclic_modules_are_unknown(tmp_path):
    (tmp_path / "main.tf").write_text('module "loop" { source = "./child" }')
    child = tmp_path / "child"
    child.mkdir()
    (child / "main.tf").write_text('module "loop" { source = "../" }')
    row = estimate_root_module(tmp_path, FixturePricing())["resources"][0]
    assert row["address"] == "module.loop.module.loop"
    assert row["monthly_usd"] is None
    assert "cycle" in row["reason"].lower()


def test_terragrunt_unit_local_tfvars_are_not_silently_ignored(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text("""
        variable "instance_type" { default = "t3.micro" }
        resource "aws_instance" "worker" { instance_type = var.instance_type }
    """)
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "terragrunt.hcl").write_text('terraform { source = "../module" }')
    (unit / "terraform.tfvars").write_text('instance_type = "t3.small"')
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["monthly_usd"] is None
    assert "unit-local" in row["reason"]


def test_module_outputs_resolve_counts_only_when_the_output_is_fully_literal(tmp_path):
    flag = tmp_path / "modules" / "flag"
    flag.mkdir(parents=True)
    (flag / "main.tf").write_text("""
        variable "enabled" { default = null }
        variable "context" { default = { enabled = true } }
        locals {
          input   = { enabled = var.enabled == null ? var.context.enabled : var.enabled }
          enabled = local.input.enabled
        }
        resource "aws_instance" "inside" { instance_type = "t3.micro" }
        output "enabled" { value = local.enabled }
        output "from_resource" { value = aws_instance.inside.id }
        output "partly_known" { value = { enabled = local.enabled, id = aws_instance.inside.id } }
    """)
    (tmp_path / "main.tf").write_text("""
        module "on"  { source = "./modules/flag" }
        module "off" {
          source  = "./modules/flag"
          enabled = false
        }
        module "later" {
          source  = "./modules/flag"
          enabled = module.on.enabled
        }
        module "many" {
          count  = 2
          source = "./modules/flag"
        }
        resource "aws_instance" "when_on"       { count = module.on.enabled ? 1 : 0
                                                  instance_type = "t3.micro" }
        resource "aws_instance" "when_off"      { count = module.off.enabled ? 1 : 0
                                                  instance_type = "t3.micro" }
        resource "aws_instance" "chained"       { count = module.later.enabled ? 1 : 0
                                                  instance_type = "t3.micro" }
        resource "aws_instance" "resource_out"  { count = module.on.from_resource == "" ? 1 : 0
                                                  instance_type = "t3.micro" }
        resource "aws_instance" "partial_out"   { count = module.on.partly_known.enabled ? 1 : 0
                                                  instance_type = "t3.micro" }
        resource "aws_instance" "counted_module" { count = module.many[0].enabled ? 1 : 0
                                                   instance_type = "t3.micro" }
        resource "aws_instance" "missing_output" { count = module.on.absent ? 1 : 0
                                                   instance_type = "t3.micro" }
    """)
    rows = {row["address"]: row for row in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["aws_instance.when_on"]["status"] == "partial"
    assert rows["aws_instance.when_off"]["status"] == "not-created"
    assert rows["aws_instance.chained"]["status"] == "partial"
    # An output that depends on a resource, or only partly resolves, is never guessed.
    for name in ("resource_out", "partial_out", "counted_module", "missing_output"):
        row = rows[f"aws_instance.{name}"]
        assert row["status"] == "unknown" and row["monthly_usd"] is None, name


def test_for_each_resolves_literal_lists(tmp_path):
    (tmp_path / "main.tf").write_text("""
        resource "aws_instance" "workers" {
          for_each      = ["one", "two"]
          instance_type = "t3.micro"
        }
    """)
    rows = estimate_root_module(tmp_path, FixturePricing())["resources"]
    assert {row["address"] for row in rows} == {
        'aws_instance.workers["one"]',
        'aws_instance.workers["two"]',
    }


def test_for_each_resolves_toset_lists(tmp_path):
    (tmp_path / "main.tf").write_text("""
        locals { zones = ["one", "two"] }
        resource "aws_instance" "workers" {
          for_each      = toset(local.zones)
          instance_type = "t3.micro"
        }
    """)
    rows = estimate_root_module(tmp_path, FixturePricing())["resources"]
    assert {row["address"] for row in rows} == {
        'aws_instance.workers["one"]',
        'aws_instance.workers["two"]',
    }


def test_module_list_outputs_and_list_comprehensions_resolve_for_counts(tmp_path):
    vpc = tmp_path / "modules" / "vpc"
    vpc.mkdir(parents=True)
    (vpc / "main.tf").write_text("""
        output "private_subnets" {
          value = ["subnet-a", "subnet-b"]
        }
    """)
    (tmp_path / "main.tf").write_text("""
        module "vpc" { source = "./modules/vpc" }
        resource "aws_instance" "from_output" {
          count         = length([for subnet in module.vpc.private_subnets : subnet if subnet != ""])
          instance_type = "t3.micro"
        }
    """)
    row = estimate_root_module(tmp_path, FixturePricing())["resources"][0]
    assert row["status"] == "partial"
    assert row["address"] == "aws_instance.from_output"
    assert row["catalog_pricing"]["quantity"] == 1460


def test_module_outputs_do_not_loop_on_module_cycles(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "main.tf").write_text('module "b" { source = "../" }\noutput "x" { value = true }')
    (tmp_path / "main.tf").write_text("""
        module "a" { source = "./a" }
        resource "aws_instance" "i" { count = module.a.x ? 1 : 0
                                      instance_type = "t3.micro" }
    """)
    rows = {row["address"]: row for row in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["aws_instance.i"]["status"] == "partial"
    assert rows["module.a.module.b"]["status"] == "unknown"


def test_optional_object_attributes_apply_null_and_literal_defaults(tmp_path):
    (tmp_path / "main.tf").write_text("""
        variable "rc" {
          type = object({ role = optional(string), rule = optional(any), size = optional(number, 3) })
          default = {}
        }
        resource "aws_s3_bucket_replication_configuration" "off" {
          count = var.rc.rule != null ? 1 : 0
          bucket = "b"
        }
        resource "aws_instance" "default_size" {
          count = var.rc.size
          instance_type = "t3.micro"
        }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["aws_s3_bucket_replication_configuration.off"]["status"] == "not-created"
    assert rows["aws_instance.default_size"]["monthly_usd"] == 219.0


def test_nonnullable_module_variables_use_defaults_for_null_inputs(tmp_path):
    child = tmp_path / "child"
    child.mkdir()
    (child / "main.tf").write_text("""
        variable "enabled" { type = bool nullable = false default = true }
        variable "disabled" { type = bool nullable = false default = false }
        variable "nullable" { type = bool default = true }
        variable "unknown" { type = bool nullable = false default = true }
        variable "overridden" { type = bool nullable = false default = true }
        output "enabled" { value = var.enabled }
        resource "aws_instance" "enabled" {
          count = var.enabled ? 1 : 0
          instance_type = "t3.micro"
        }
        resource "aws_instance" "disabled" {
          count = var.disabled ? 1 : 0
          instance_type = "t3.micro"
        }
        resource "aws_instance" "nullable" {
          count = var.nullable == null ? 0 : 1
          instance_type = "t3.micro"
        }
        resource "aws_instance" "unknown" {
          count = var.unknown ? 1 : 0
          instance_type = "t3.micro"
        }
        resource "aws_instance" "overridden" {
          count = var.overridden ? 1 : 0
          instance_type = "t3.micro"
        }
    """)
    (tmp_path / "main.tf").write_text("""
        module "child" {
          source = "./child"
          enabled = null
          disabled = null
          nullable = null
          unknown = var.missing
          overridden = false
        }
        resource "aws_instance" "from_output" {
          count = module.child.enabled ? 1 : 0
          instance_type = "t3.micro"
        }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["module.child.aws_instance.enabled"]["status"] == "partial"
    assert rows["module.child.aws_instance.disabled"]["status"] == "not-created"
    assert rows["module.child.aws_instance.nullable"]["status"] == "not-created"
    assert rows["module.child.aws_instance.unknown"]["status"] == "unknown"
    assert rows["module.child.aws_instance.overridden"]["status"] == "not-created"
    assert rows["aws_instance.from_output"]["status"] == "partial"


def test_map_object_optional_defaults_resolve_for_each_filters(tmp_path):
    (tmp_path / "main.tf").write_text("""
        variable "addons" {
          type = map(object({ before_compute = optional(bool, false) }))
          default = {
            defaulted      = {}
            null_defaulted = { before_compute = null }
            before         = { before_compute = true }
          }
        }
        resource "aws_instance" "after_compute" {
          for_each      = { for k, v in var.addons : k => v if !v.before_compute }
          instance_type = "t3.micro"
        }
    """)
    rows = {row["address"]: row for row in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert set(rows) == {
        'aws_instance.after_compute["defaulted"]',
        'aws_instance.after_compute["null_defaulted"]',
    }
    assert rows['aws_instance.after_compute["defaulted"]']["monthly_usd"] == 73.0
    assert rows['aws_instance.after_compute["null_defaulted"]']["monthly_usd"] == 73.0


def test_terragrunt_envcommon_include_read_config_and_generated_provider(tmp_path):
    (tmp_path / ".git").mkdir()
    module = tmp_path / "modules" / "worker"
    module.mkdir(parents=True)
    (module / "main.tf").write_text("""
        variable "instance_type" { type = string }
        resource "aws_instance" "worker" { instance_type = var.instance_type }
    """)
    envcommon = tmp_path / "live" / "_envcommon"
    envcommon.mkdir(parents=True)
    (envcommon / "worker.hcl").write_text("""
        terraform { source = "${get_repo_root()}//modules/worker" }
        inputs = { instance_type = "t3.small" }
    """)
    live = tmp_path / "live"
    (live / "root.hcl").write_text("""
        locals {
          region_vars = read_terragrunt_config(find_in_parent_folders("region.hcl"))
          region      = local.region_vars.locals.region
        }
        generate "provider" {
          path      = "provider.tf"
          if_exists = "overwrite_terragrunt"
          contents  = <<EOF
provider "aws" {
  region              = "${local.region}"
  allowed_account_ids = [${local.unknown_account_id}]
}
EOF
        }
    """)
    region_dir = live / "aws" / "us-west-2"
    unit = region_dir / "app"
    unit.mkdir(parents=True)
    (live / "aws" / "cloud.hcl").write_text('locals { cloud = "aws" }')
    (region_dir / "region.hcl").write_text('locals { region = "us-west-2" }')
    (unit / "terragrunt.hcl").write_text("""
        include "root" { path = find_in_parent_folders("root.hcl") }
        include "envcommon" {
          path           = "${dirname(find_in_parent_folders("cloud.hcl"))}/../_envcommon/worker.hcl"
          merge_strategy = "deep"
        }
        inputs = { instance_type = "t3.micro" }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    row = rows["live/aws/us-west-2/app::aws_instance.worker"]
    assert row["region"] == "us-west-2"
    assert row["monthly_usd"] == 73.0


def test_terragrunt_unresolved_inputs_preserve_literals_without_guessing_defaults(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    child = module / "child"
    child.mkdir()
    (child / "main.tf").write_text("""
        variable "instance_type" { default = "t3.micro" }
        output "instance_type" { value = var.instance_type }
    """)
    (module / "main.tf").write_text("""
        variable "defaulted_type" { default = "t3.micro" }
        variable "overridden_type" { default = "t3.small" }
        module "child" {
          source = "./child"
          instance_type = var.defaulted_type
        }
        resource "aws_instance" "literal" { instance_type = "t3.micro" }
        resource "aws_instance" "defaulted" { instance_type = var.defaulted_type }
        resource "aws_instance" "overridden" { instance_type = var.overridden_type }
        resource "aws_instance" "child_output" { instance_type = module.child.instance_type }
    """)
    (tmp_path / "root.hcl").write_text("""
        locals { secret = get_env("SECRET_FILE") }
        inputs = merge(local.secret, { region = "us-east-1" })
    """)
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "terragrunt.hcl").write_text("""
        include "root" { path = find_in_parent_folders("root.hcl") }
        terraform { source = "../module" }
        inputs = { overridden_type = "t3.micro" }
    """)
    rows = {r["address"]: r for r in estimate_root_module(tmp_path, FixturePricing())["resources"]}
    assert rows["unit::aws_instance.literal"]["monthly_usd"] == 73.0
    assert rows["unit::aws_instance.overridden"]["monthly_usd"] == 73.0
    # Unresolved parent inputs could override defaulted_type, so its default must not be assumed.
    assert rows["unit::aws_instance.defaulted"]["monthly_usd"] is None
    assert rows["unit::aws_instance.child_output"]["monthly_usd"] is None


def test_terragrunt_extra_arguments_allow_non_var_flags_and_block_var_files(tmp_path):
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text('resource "aws_instance" "worker" { instance_type = "t3.micro" }')
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "terragrunt.hcl").write_text("""
        terraform {
          source = "../module"
          extra_arguments "auto_approve" {
            commands  = ["apply"]
            arguments = ["-auto-approve"]
          }
        }
    """)
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["monthly_usd"] == 73.0

    (unit / "terragrunt.hcl").write_text("""
        terraform {
          source = "../module"
          extra_arguments "vars" {
            commands           = ["plan"]
            required_var_files = ["extra.tfvars"]
          }
        }
    """)
    row = estimate_root_module(unit, FixturePricing())["resources"][0]
    assert row["monthly_usd"] is None
    assert "extra_arguments" in row["reason"]


def test_terragrunt_read_config_and_repo_root_stay_within_scanned_root(tmp_path):
    from optimizemycosts.scanner.static_modules import _Unresolved, _evaluate_terragrunt_expression

    (tmp_path / ".git").mkdir()
    (tmp_path / "outside.hcl").write_text('locals { secret = "nope" }')
    root = tmp_path / "subdir"
    root.mkdir()
    with pytest.raises(_Unresolved):
        _evaluate_terragrunt_expression('${read_terragrunt_config("../outside.hcl")}', root, root, root)
    with pytest.raises(_Unresolved):
        _evaluate_terragrunt_expression("${get_repo_root()}", root, root, root)


def test_nat_gateway_data_processing_and_lb_lcu_usage_scenarios(tmp_path):
    class UsageCatalog:
        def prices(self, service, region, *, product_family=None, attributes=None, usage_suffix=None, **_kwargs):
            rates = {
                ("AmazonEC2", "NAT Gateway", "NatGateway-Hours"): ("Hrs", "0.045"),
                ("AmazonEC2", "NAT Gateway", "NatGateway-Bytes"): ("GB", "0.045"),
                ("AWSELB", "Load Balancer-Application", "LoadBalancerUsage"): ("Hrs", "0.0225"),
                ("AWSELB", "Load Balancer-Application", "LCUUsage"): ("LCU-Hrs", "0.008"),
                ("AWSELB", "Load Balancer-Network", "LoadBalancerUsage"): ("Hrs", "0.0225"),
                ("AWSELB", "Load Balancer-Network", "LCUUsage"): ("LCU-Hrs", "0.006"),
            }
            unit, usd = rates[(service, product_family, usage_suffix)]
            return {
                "products": [{
                    "product": {
                        "sku": f"sku-{usage_suffix}",
                        "productFamily": product_family,
                        "attributes": {"regionCode": region, **(attributes or {}), "usagetype": f"EUC1-{usage_suffix}"},
                    },
                    "terms": {"OnDemand": {"term": {
                        "effectiveDate": "2026-11-01T00:00:00Z",
                        "priceDimensions": {"d": {
                            "unit": unit, "beginRange": "0", "endRange": "Inf",
                            "pricePerUnit": {"USD": usd},
                        }},
                    }}},
                }],
                "next_offset": None, "publication_date": "2026-11-01T00:00:00Z", "warnings": [],
            }

    (tmp_path / "main.tf").write_text("""
        provider "aws" { region = "eu-central-1" }
        resource "aws_nat_gateway" "nat" { subnet_id = "subnet-1" }
        resource "aws_lb" "alb" { load_balancer_type = "application" }
        resource "aws_lb" "nlb" { load_balancer_type = "network" }
    """)
    usage_file = tmp_path / "usage.json"
    usage_file.write_text(json.dumps({
        "aws_nat_gateway.nat": {"monthly_gateway_hours": 730, "monthly_data_processed_gb": 1000},
        "aws_lb.alb": {"monthly_alb_hours": 730, "monthly_alb_lcu_hours": 500},
        "aws_lb.nlb": {"monthly_nlb_hours": 730, "monthly_nlb_lcu_hours": 500},
    }))
    rows = {r["address"]: r for r in estimate_root_module(
        tmp_path, FixturePricing(), usage=load_usage(usage_file), usage_catalog=UsageCatalog(),
    )["resources"]}
    assert rows["aws_nat_gateway.nat"]["status"] == "scenario"
    assert rows["aws_nat_gateway.nat"]["monthly_usd"] == 77.85
    assert rows["aws_lb.alb"]["monthly_usd"] == 20.43
    assert rows["aws_lb.nlb"]["monthly_usd"] == 19.43

    pricing = PublicCatalogPricing(region="eu-central-1", offline=True)
    baseline = estimate_root_module(tmp_path, pricing)
    profiled = estimate_root_module(tmp_path, pricing, usage_catalog=UsageCatalog(), usage_profile="small")
    baseline_rows = {row["address"]: row for row in baseline["resources"]}
    profile_rows = {row["address"]: row for row in profiled["resources"]}
    for address in ("aws_nat_gateway.nat", "aws_lb.alb", "aws_lb.nlb"):
        assert profile_rows[address]["monthly_usd"] == baseline_rows[address]["monthly_usd"]
        assert profile_rows[address]["status"] == baseline_rows[address]["status"] == "partial"
        assert profile_rows[address]["usage_profile"]["status"] == "scenario"
    assert profiled["cost_completeness"]["known_subtotal_monthly_usd"] == baseline["cost_completeness"]["known_subtotal_monthly_usd"]

    # Mismatched ALB/NLB usage fields are rejected.
    bad_usage = tmp_path / "bad_usage.json"
    bad_usage.write_text(json.dumps({"aws_lb.alb": {"monthly_nlb_lcu_hours": 100}}))
    with pytest.raises(ValueError, match="NLB usage fields"):
        estimate_root_module(tmp_path, FixturePricing(), usage=load_usage(bad_usage), usage_catalog=UsageCatalog())

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import _pricing_query_warning, app
from optimizemycosts.enrich import enrich_findings
from optimizemycosts.models import Category
from optimizemycosts.pricing.aws import CatalogPrice, PublicCatalogPricing
from optimizemycosts.scanner.terraform import TerraformPlanScanner


def _write_plan(tmp_path, resource_changes, configuration=None):
    payload = {
        "format_version": "1.2",
        "resource_changes": resource_changes,
    }
    if configuration is not None:
        payload["configuration"] = configuration
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(payload), encoding="utf-8")
    return plan_path


def _change(resource_type, address, actions, before, after):
    return {
        "address": address,
        "mode": "managed",
        "type": resource_type,
        "change": {
            "actions": actions,
            "before": before,
            "after": after,
        },
    }


def test_declarative_plan_scenarios_preserve_unknowns_and_sensitive_values(tmp_path, monkeypatch):
    def prices(self, service, region, **kwargs):
        assert service == "ExampleService"
        attributes = kwargs["attributes"]
        rate = {"small": "0.1", "large": "0.2"}[attributes["instanceType"]]
        return {
            "products": [{
                "product": {
                    "sku": "sku", "productFamily": "Compute",
                    "attributes": {**attributes, "usagetype": "InstanceHours"},
                },
                "terms": {"OnDemand": {"term": {
                    "effectiveDate": "2026-01-01",
                    "priceDimensions": {"hour": {
                        "unit": "Hrs", "beginRange": "0", "endRange": "Inf",
                        "pricePerUnit": {"USD": rate},
                    }},
                }}},
            }],
            "next_offset": None, "publication_date": "2026-01-01", "warnings": [],
        }

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.OfferCatalog.prices", prices)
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
        quantity: {fixed: 730}
""")
    unknown = _change("aws_example_service", "aws_example_service.unknown", ["create"], None, {"instance_type": "small"})
    unknown["change"]["after_unknown"] = {"instance_type": True}
    sensitive = _change("aws_example_service", "aws_example_service.sensitive", ["create"], None, {"instance_type": "secret-value"})
    sensitive["change"]["after_sensitive"] = {"instance_type": True}
    missing_region = _change("aws_example_service", "aws_example_service.region", ["create"], None, {"instance_type": "small"})
    missing_region["change"]["after_unknown"] = {"region": True}
    plan = _write_plan(tmp_path, [
        _change("aws_example_service", "aws_example_service.change", ["update"],
                {"instance_type": "small"}, {"instance_type": "large"}),
        _change("aws_example_service", "aws_example_service.deleted", ["delete"],
                {"instance_type": "small"}, None),
        _change("aws_example_service", "aws_example_service.unknown_provider", ["create"],
                None, {"instance_type": "small"}),
        _change("aws_example_service", "module.workers[0].aws_example_service.item", ["create"],
                None, {"instance_type": "small"}),
        unknown, sensitive, missing_region,
    ], configuration={
        "provider_config": {
            "aws.unknown": {"expressions": {"region": {"references": ["var.region"]}}},
            "aws.west": {"expressions": {"region": {"constant_value": "us-west-2"}}},
        },
        "root_module": {
            "resources": [{
                "address": "aws_example_service.unknown_provider", "provider_config_key": "aws.unknown",
            }],
            "module_calls": {"workers": {"module": {"resources": [{
                "address": "aws_example_service.item", "provider_config_key": "aws.west",
            }]}}},
        },
    })
    args = [
        "scan-plan", str(plan), "--pricing-source", "aws-regional", "--offline",
        "--specs-file", str(spec), "--json", "--fail-on-cost-increase", "1",
    ]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert "secret-value" not in result.output
    payload = json.loads(result.output)
    assert payload["unsupported_aws_resource_changes"] == 0
    rows = {r["resource_name"]: r for r in payload["findings"]}
    change = rows["aws_example_service.change"]
    assert (change["current_monthly_cost"], change["optimized_monthly_cost"]) == (73, 146)
    assert change["meta"]["pricing_support"] == "manual-scenario"
    assert rows["aws_example_service.deleted"]["optimized_monthly_cost"] == 0
    unresolved = rows["aws_example_service.unknown_provider"]
    assert unresolved["optimized_monthly_cost"] is None
    assert "region is unresolved" in unresolved["meta"]["scenario_pricing"]["after"]["reason"]
    module = rows["module.workers[0].aws_example_service.item"]
    assert module["optimized_monthly_cost"] == 73
    assert module["region"] == "us-west-2"
    for name in ("unknown", "sensitive", "region"):
        row = rows[f"aws_example_service.{name}"]
        assert row["optimized_monthly_cost"] is None
        assert "unknown or sensitive" in row["meta"]["scenario_pricing"]["after"]["reason"]


def test_declarative_plan_masks_mapped_product_family_and_usage_type(tmp_path):
    from optimizemycosts.pricing.declarative import ComponentSpec
    from optimizemycosts.scanner.declarative_plan import scenario_finding

    class Catalog:
        def prices(self, *args, **kwargs):
            raise AssertionError("Sensitive or unknown pricing fields must not be queried.")

    spec = ComponentSpec(
        name="hour", service_code="Example", product_family={"attribute": "family", "map": {"a": "A"}},
        filters={"group": "test"}, usage_type_suffix={"attribute": "usage", "map": {"b": "B"}},
        unit="Hrs", quantity={"fixed": 730},
    )
    for mask, field in (("after_sensitive", "family"), ("after_unknown", "usage")):
        finding = scenario_finding(
            Catalog(), (spec,), "aws_example", "aws_example.x", ["create"],
            {"before": None, "after": {"family": "a", "usage": "b"}, mask: {field: True}},
            "plan.json", "eu-central-1",
        )
        assert finding.optimized_monthly_cost is None
        assert "unknown or sensitive" in finding.meta["scenario_pricing"]["after"]["reason"]


def test_builtin_plan_guards_prevent_unresolved_or_unsupported_pricing(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("Unsupported configurations must not query the catalog.")

    monkeypatch.setattr("optimizemycosts.pricing.offer_catalog.OfferCatalog.prices", unexpected)
    unknown = _change("aws_instance", "aws_instance.unknown", ["create"], None, {
        "instance_type": "m5.large", "tenancy": "default",
    })
    unknown["change"]["after_unknown"] = {"tenancy": True}
    plan = _write_plan(tmp_path, [
        _change("aws_instance", "aws_instance.dedicated", ["create"], None,
                {"instance_type": "m5.large", "tenancy": "dedicated"}),
        _change("aws_eks_cluster", "aws_eks_cluster.outpost", ["create"], None,
                {"outpost_config": [{"outpost_arns": ["sensitive"]}]}),
        _change("aws_redshift_cluster", "aws_redshift_cluster.multi", ["create"], None,
                {"node_type": "ra3.xlplus", "number_of_nodes": 4}),
        unknown,
    ])
    specs_dir = Path(__file__).resolve().parent.parent / "specs"
    result = CliRunner().invoke(app, [
        "scan-plan", str(plan), "--pricing-source", "aws-regional", "--offline",
        "--specs-dir", str(specs_dir), "--json",
    ])
    assert result.exit_code == 0, result.output
    assert "sensitive" not in result.output.replace("unknown or sensitive", "")
    rows = {r["resource_name"]: r for r in json.loads(result.output)["findings"]}
    assert all(row["optimized_monthly_cost"] is None for row in rows.values())
    assert "tenancy" in rows["aws_instance.dedicated"]["meta"]["scenario_pricing"]["after"]["reason"]
    assert "unknown or sensitive" in rows["aws_instance.unknown"]["meta"]["scenario_pricing"]["after"]["reason"]
    assert "outpost_config" in rows["aws_eks_cluster.outpost"]["meta"]["scenario_pricing"]["after"]["reason"]
    assert "node" in rows["aws_redshift_cluster.multi"]["meta"]["scenario_pricing"]["after"]["reason"]


def test_static_and_terraform_plan_agree_on_fixed_components(tmp_path):
    (tmp_path / "main.tf").write_text("""
        resource "aws_db_instance" "database" {
          engine = "postgres"
          instance_class = "db.t3.micro"
          multi_az = false
        }
        resource "aws_ebs_volume" "disk" {
          type = "gp3"
          size = 100
          iops = 3000
          throughput = 125
        }
        resource "aws_lb" "api" { load_balancer_type = "application" }
    """)
    plan_path = _write_plan(tmp_path, [
        _change("aws_db_instance", "aws_db_instance.database", ["create"], None, {
            "engine": "postgres", "instance_class": "db.t3.micro", "multi_az": False,
        }),
        _change("aws_ebs_volume", "aws_ebs_volume.disk", ["create"], None, {
            "type": "gp3", "size": 100, "iops": 3000, "throughput": 125,
        }),
        _change("aws_lb", "aws_lb.api", ["create"], None, {
            "load_balancer_type": "application",
        }),
    ])
    runner = CliRunner()
    static = runner.invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])
    planned = runner.invoke(app, ["scan-plan", str(plan_path), "--offline", "--json"])
    assert static.exit_code == 0, static.output
    assert planned.exit_code == 0, planned.output
    static_rows = {r["address"]: r for r in json.loads(static.output)["resources"]}
    plan_rows = {
        r["resource_name"]: r for r in json.loads(planned.output)["findings"]
        if r["category"] == "cost-change" and r["meta"].get("plan_change")
    }
    for address in ("aws_db_instance.database", "aws_ebs_volume.disk", "aws_lb.api"):
        assert static_rows[address]["monthly_usd"] is not None
        assert static_rows[address]["monthly_usd"] == plan_rows[address]["optimized_monthly_cost"]


def test_redshift_static_and_plan_match_node_hours_and_keep_other_costs_unknown(tmp_path):
    (tmp_path / "main.tf").write_text("""
        resource "aws_redshift_cluster" "warehouse" {
          node_type = "ra3.xlplus"
          cluster_type = "multi-node"
          number_of_nodes = 2
          multi_az = false
          master_password = "do-not-report"
        }
        resource "aws_redshift_cluster" "single" {
          node_type = "ra3.xlplus"
          cluster_type = "single-node"
          multi_az = false
        }
        resource "aws_redshift_cluster" "unknown" {
          node_type = "ra3.xlplus"
          cluster_type = "multi-node"
          number_of_nodes = var.nodes
          multi_az = false
        }
        resource "aws_redshift_cluster" "multi" {
          node_type = "ra3.xlplus"
          cluster_type = "multi-node"
          number_of_nodes = 2
          multi_az = true
        }
    """)
    values = {
        "node_type": "ra3.xlplus", "cluster_type": "multi-node",
        "number_of_nodes": 2, "multi_az": False, "master_password": "do-not-report",
    }
    unknown = _change("aws_redshift_cluster", "aws_redshift_cluster.unknown",
                      ["update"], values, values)
    unknown["change"]["after_unknown"] = {"number_of_nodes": True}
    plan_path = _write_plan(tmp_path, [
        _change("aws_redshift_cluster", "aws_redshift_cluster.warehouse", ["create"], None, values),
        _change("aws_redshift_cluster", "aws_redshift_cluster.removed", ["delete"], values, None),
        _change("aws_redshift_cluster", "aws_redshift_cluster.scale", ["update"], values,
                {**values, "number_of_nodes": 3}),
        unknown,
        _change("aws_redshift_cluster", "aws_redshift_cluster.multi", ["create"], None,
                {**values, "multi_az": True}),
        _change("aws_redshift_cluster", "aws_redshift_cluster.region_change", ["update"],
                {**values, "region": "eu-central-1"}, {**values, "region": "us-east-1"}),
        _change("aws_redshift_cluster", "aws_redshift_cluster.explicit_region", ["create"],
                None, {**values, "region": "eu-west-1"}),
    ])
    runner = CliRunner()
    static = runner.invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])
    planned = runner.invoke(app, ["scan-plan", str(plan_path), "--offline", "--json"])
    assert static.exit_code == 0, static.output
    assert planned.exit_code == 0, planned.output
    assert "do-not-report" not in planned.output
    static_rows = {r["address"]: r for r in json.loads(static.output)["resources"]}
    payload = json.loads(planned.output)
    plan_rows = {r["resource_name"]: r for r in payload["findings"] if r["meta"].get("plan_change")}
    rate = PublicCatalogPricing(offline=True).redshift_node_hourly_quote("ra3.xlplus")
    assert rate is not None
    assert static_rows["aws_redshift_cluster.warehouse"]["monthly_usd"] == round(rate.amount * 730 * 2, 2)
    assert static_rows["aws_redshift_cluster.single"]["monthly_usd"] == round(rate.amount * 730, 2)
    assert static_rows["aws_redshift_cluster.unknown"]["monthly_usd"] is None
    assert static_rows["aws_redshift_cluster.multi"]["monthly_usd"] is None
    assert static_rows["aws_redshift_cluster.warehouse"]["catalog_pricing"]["catalog_publication_date"] == rate.catalog_publication_date
    assert plan_rows["aws_redshift_cluster.warehouse"]["optimized_monthly_cost"] == static_rows["aws_redshift_cluster.warehouse"]["monthly_usd"]
    assert plan_rows["aws_redshift_cluster.removed"]["optimized_monthly_cost"] == 0.0
    assert plan_rows["aws_redshift_cluster.scale"]["estimated_monthly_change"] == round(
        round(rate.amount * 730 * 3, 2) - round(rate.amount * 730 * 2, 2), 2
    )
    assert plan_rows["aws_redshift_cluster.unknown"]["optimized_monthly_cost"] is None
    assert plan_rows["aws_redshift_cluster.multi"]["optimized_monthly_cost"] is None
    assert plan_rows["aws_redshift_cluster.region_change"]["estimated_monthly_change"] is None
    west_rate = PublicCatalogPricing(offline=True).redshift_node_hourly_quote("ra3.xlplus", "eu-west-1")
    assert west_rate is not None
    assert plan_rows["aws_redshift_cluster.explicit_region"]["region"] == "eu-west-1"
    assert plan_rows["aws_redshift_cluster.explicit_region"]["optimized_monthly_cost"] == round(west_rate.amount * 730 * 2, 2)
    assert sum(r["meta"].get("pricing_support") == "usage-based-unpriced" for r in payload["findings"]) == 7
    assert payload["unsupported_aws_resource_changes"] == 0


def test_opensearch_data_node_estimates_are_partial_and_unknown_values_stay_unknown(tmp_path):
    (tmp_path / "main.tf").write_text("""
        resource "aws_opensearch_domain" "search" {
          count = 2
          cluster_config {
            instance_type = "m6g.large.search"
            instance_count = 2
            dedicated_master_enabled = true
            dedicated_master_type = "m6g.large.search"
            dedicated_master_count = 3
          }
        }
        resource "aws_opensearch_domain" "unknown" {
          cluster_config {
            instance_type = "m6g.large.search"
            instance_count = var.nodes
          }
        }
    """)
    values = {"cluster_config": [{
        "instance_type": "m6g.large.search", "instance_count": 2,
        "dedicated_master_enabled": True, "dedicated_master_type": "m6g.large.search",
        "dedicated_master_count": 3, "master_user_password": "do-not-report",
    }]}
    unknown = _change("aws_opensearch_domain", "aws_opensearch_domain.unknown", ["update"], values, values)
    unknown["change"]["after_unknown"] = {"cluster_config": [{"instance_count": True}]}
    unknown_region = _change("aws_opensearch_domain", "aws_opensearch_domain.unknown_region", ["create"], None, values)
    unknown_region["change"]["after_unknown"] = {"region": True}
    plan_path = _write_plan(tmp_path, [
        _change("aws_opensearch_domain", "aws_opensearch_domain.search", ["create"], None, values),
        _change("aws_opensearch_domain", "aws_opensearch_domain.removed", ["delete"], values, None),
        _change("aws_opensearch_domain", "aws_opensearch_domain.scale", ["update"], values, {
            "cluster_config": [{
                "instance_type": "m6g.large.search", "instance_count": 3,
                "dedicated_master_enabled": True, "dedicated_master_type": "m6g.large.search",
                "dedicated_master_count": 3,
            }],
        }),
        unknown,
        unknown_region,
        _change("aws_opensearch_domain", "aws_opensearch_domain.region_change", ["update"],
                {**values, "region": "eu-central-1"}, {**values, "region": "us-east-1"}),
        _change("aws_opensearch_domain", "aws_opensearch_domain.invalid_region", ["create"], None,
                {**values, "region": 123}),
        _change("aws_opensearch_domain", "aws_opensearch_domain.west", ["create"], None,
                {**values, "region": "eu-west-1"}),
    ])
    runner = CliRunner()
    static = runner.invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])
    planned = runner.invoke(app, ["scan-plan", str(plan_path), "--offline", "--json"])
    assert static.exit_code == 0, static.output
    assert planned.exit_code == 0, planned.output
    assert "do-not-report" not in planned.output
    static_rows = {row["address"]: row for row in json.loads(static.output)["resources"]}
    payload = json.loads(planned.output)
    plan_rows = {row["resource_name"]: row for row in payload["findings"] if row["meta"].get("plan_change")}
    rate = PublicCatalogPricing(offline=True).opensearch_node_hourly_quote("m6g.large.search")
    assert rate is not None
    assert static_rows["aws_opensearch_domain.search"]["monthly_usd"] == round(rate.amount * 730 * 5 * 2, 2)
    assert static_rows["aws_opensearch_domain.unknown"]["monthly_usd"] is None
    # Two data nodes plus three dedicated main nodes share one price table.
    assert plan_rows["aws_opensearch_domain.search"]["optimized_monthly_cost"] == round(rate.amount * 730 * 5, 2)
    assert plan_rows["aws_opensearch_domain.removed"]["optimized_monthly_cost"] == 0.0
    # One more data node; the three dedicated main nodes are unchanged.
    assert plan_rows["aws_opensearch_domain.scale"]["estimated_monthly_change"] == round(
        round(rate.amount * 730 * 6, 2) - round(rate.amount * 730 * 5, 2), 2
    )
    for name in ("unknown", "unknown_region", "region_change", "invalid_region"):
        assert plan_rows[f"aws_opensearch_domain.{name}"]["optimized_monthly_cost"] is None
    west = PublicCatalogPricing(offline=True).opensearch_node_hourly_quote("m6g.large.search", "eu-west-1")
    assert west is not None
    assert plan_rows["aws_opensearch_domain.west"]["optimized_monthly_cost"] == round(west.amount * 730 * 5, 2)
    assert sum(row["meta"].get("pricing_support") == "usage-based-unpriced" for row in payload["findings"]) == 8
    assert payload["unsupported_aws_resource_changes"] == 0


def test_terragrunt_fixture_cli_uses_bundled_prices_without_network(monkeypatch):
    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline mode must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", unexpected_network)
    path = Path(__file__).parent / "fixtures" / "terraform" / "terragrunt-mock-plan.json"
    result = CliRunner().invoke(app, ["scan-plan", str(path), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    rows = {
        r["resource_name"]: r for r in json.loads(result.output)["findings"]
        if r["category"] == "cost-change"
    }
    pricing = PublicCatalogPricing(region="eu-central-1", offline=True)
    ec2 = pricing.on_demand_hourly_quote("t3.micro")
    ebs = pricing.ebs_storage_quote("gp3")
    nat = pricing.nat_gateway_hourly_quote()
    assert ec2 is not None and ebs is not None and nat is not None
    assert rows["module.ec2.aws_instance.this"]["optimized_monthly_cost"] == round(ec2.amount * 730, 2)
    assert rows["module.ec2.aws_instance.this.root_block_device[0]"]["optimized_monthly_cost"] == round(ebs.amount * 20, 2)
    # The plan reports the unset computed availability_mode as unknown; the configuration omits it,
    # so the documented provider default (zonal) applies and the zonal hourly price is used.
    assert rows["module.vpc.aws_nat_gateway.this"]["optimized_monthly_cost"] == round(nat.amount * 730, 2)
    assert rows["module.vpc.aws_cloudwatch_log_group.flow_logs"]["optimized_monthly_cost"] is None


def test_load_balancer_plan_changes_price_fixed_component_and_leave_usage_unknown(tmp_path):
    unknown_change = _change("aws_lb", "aws_lb.unknown", ["update"],
                             {"load_balancer_type": "application"},
                             {"load_balancer_type": "application"})
    unknown_change["change"]["after_unknown"] = {"load_balancer_type": True}
    plan_path = _write_plan(tmp_path, [
        _change("aws_lb", "aws_lb.created", ["create"], None,
                {"load_balancer_type": "application", "tags": {"secret": "not-for-report"}}),
        _change("aws_lb", "aws_lb.removed", ["delete"],
                {"load_balancer_type": "network"}, None),
        _change("aws_lb", "aws_lb.switched", ["delete", "create"],
                {"load_balancer_type": "application"}, {"load_balancer_type": "network"}),
        unknown_change,
        _change("aws_lb", "aws_lb.gateway", ["create"], None,
                {"load_balancer_type": "gateway"}),
        _change("aws_lb", "aws_lb.same", ["update"],
                {"load_balancer_type": "network"}, {"load_balancer_type": "network"}),
    ])
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "eu-central-1"
        pricing_checked_at = None
        catalog_published_at = None
        source_name = "Test catalog"

        @staticmethod
        def available():
            return True

        @staticmethod
        def load_balancer_hourly_quote(lb_type, region):
            return CatalogPrice(
                amount={"application": 0.02, "network": 0.03}[lb_type],
                currency="USD", unit="Hrs", effective_date="2026-01-01",
                description="test", sku=lb_type,
            )

    enrich_findings(findings, Pricing())
    fixed = {f.resource_name: f for f in findings if f.meta.get("plan_change")}
    assert (fixed["aws_lb.created"].current_monthly_cost, fixed["aws_lb.created"].optimized_monthly_cost) == (0.0, 14.6)
    assert (fixed["aws_lb.removed"].current_monthly_cost, fixed["aws_lb.removed"].optimized_monthly_cost) == (21.9, 0.0)
    assert fixed["aws_lb.switched"].estimated_monthly_change == 7.3
    assert fixed["aws_lb.switched"].meta["catalog_pricing"]["before"]["sku"] == "application"
    assert fixed["aws_lb.switched"].meta["catalog_pricing"]["after"]["sku"] == "network"
    assert fixed["aws_lb.unknown"].optimized_monthly_cost is None
    assert fixed["aws_lb.gateway"].optimized_monthly_cost is None
    assert "aws_lb.same" not in fixed
    usage = [f for f in findings if f.meta.get("pricing_support") == "usage-based-unpriced"]
    assert len(usage) == 6
    assert all(f.estimated_monthly_change is None for f in usage)
    assert "not-for-report" not in repr(findings)


def test_load_balancer_plan_cli_prices_bundled_catalog_and_applies_threshold(tmp_path, monkeypatch):
    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline mode must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", unexpected_network)
    plan = _write_plan(tmp_path, [
        _change("aws_lb", "module.network.aws_lb.api", ["create"], None,
                {"load_balancer_type": "application"}),
    ])
    result = CliRunner().invoke(
        app, ["scan-plan", str(plan), "--offline", "--json", "--fail-on-cost-increase", "1"]
    )
    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["unsupported_aws_resource_changes"] == 0
    fixed = next(f for f in payload["findings"] if f["meta"].get("plan_change"))
    usage = next(f for f in payload["findings"] if f["meta"].get("pricing_support") == "usage-based-unpriced")
    assert fixed["estimated_monthly_change"] == round(
        fixed["meta"]["catalog_pricing"]["after"]["unit_price"] * 730, 2
    )
    assert usage["estimated_monthly_change"] is None


def test_plan_scanner_finds_ec2_price_changes_without_copying_secrets(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_instance",
                "aws_instance.api",
                ["update"],
                {"instance_type": "t3.small", "password": "do-not-report"},
                {"instance_type": "t3.medium", "password": "do-not-report"},
            )
        ],
    )

    findings = TerraformPlanScanner().scan([plan_path])

    cost_changes = [f for f in findings if f.category == Category.COST_CHANGE]
    assert len(cost_changes) == 1
    finding = cost_changes[0]
    assert finding.category == Category.COST_CHANGE
    assert finding.meta["plan_address"] == "aws_instance.api"
    assert finding.meta["plan_actions"] == ["update"]
    assert finding.file == "plan.json"
    assert "t3.small -> t3.medium" in finding.evidence
    assert "do-not-report" not in repr(finding)
    assert finding.assumptions


def test_plan_scanner_uses_resource_region_from_plan_configuration(tmp_path):
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(
            {
                "format_version": "1.2",
                "configuration": {
                    "provider_config": {
                        "aws.frankfurt": {
                            "expressions": {
                                "region": {
                                    "constant_value": "eu-central-1",
                                }
                            }
                        },
                        "aws.oregon": {
                            "expressions": {
                                "region": {
                                    "constant_value": "us-west-2",
                                }
                            }
                        },
                    },
                    "root_module": {
                        "resources": [
                            {
                                "address": "aws_instance.frankfurt",
                                "provider_config_key": "aws.frankfurt",
                            },
                            {
                                "address": "aws_instance.oregon",
                                "provider_config_key": "aws.oregon",
                            },
                        ]
                    },
                },
                "resource_changes": [
                    _change(
                        "aws_instance",
                        "aws_instance.frankfurt",
                        ["create"],
                        None,
                        {"instance_type": "t3.small"},
                    ),
                    _change(
                        "aws_instance",
                        "aws_instance.oregon",
                        ["create"],
                        None,
                        {"instance_type": "t3.small"},
                    ),
                ],
            }
        ),
        encoding="utf-8",
    )

    findings = TerraformPlanScanner(region="us-east-1").scan([plan_path])
    cost_findings = [
        finding
        for finding in findings
        if finding.category == Category.COST_CHANGE
    ]

    assert len(cost_findings) == 2
    regions = {
        finding.resource_name: finding.region
        for finding in cost_findings
    }
    assert regions == {
        "aws_instance.frankfurt": "eu-central-1",
        "aws_instance.oregon": "us-west-2",
    }


def test_plan_evidence_does_not_copy_s3_tags(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_s3_bucket",
                "aws_s3_bucket.data",
                ["update"],
                {"tags": {"internal": "sensitive-value"}},
                {"tags": {"internal": "sensitive-value"}},
            )
        ],
    )

    findings = TerraformPlanScanner().scan([plan_path])

    assert len(findings) == 1
    assert "no inline lifecycle rule" in findings[0].evidence
    assert "sensitive-value" not in repr(findings[0])


def test_plan_pricing_computes_signed_before_after_delta(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_instance",
                "aws_instance.api",
                ["update"],
                {"instance_type": "t3.small"},
                {"instance_type": "t3.medium"},
            )
        ],
    )
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "us-east-1"

        @staticmethod
        def available():
            return True

        @staticmethod
        def on_demand_monthly(instance_type, region=None):
            return {"t3.small": 10.0, "t3.medium": 20.0}.get(instance_type)

    assert enrich_findings(findings, Pricing())
    finding = next(f for f in findings if f.category == Category.COST_CHANGE)
    assert finding.current_monthly_cost == 10.0
    assert finding.optimized_monthly_cost == 20.0
    assert finding.estimated_monthly_change == 10.0
    assert finding.estimated_monthly_savings is None


def test_plan_pricing_covers_ebs_storage_when_all_cost_inputs_are_known(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_ebs_volume",
                "aws_ebs_volume.data",
                ["update"],
                {"type": "gp2", "size": 100},
                {"type": "gp2", "size": 200},
            )
        ],
    )
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "us-east-1"
        pricing_checked_at = datetime(2026, 11, 20, tzinfo=timezone.utc)

        @staticmethod
        def available():
            return True

        @staticmethod
        def ebs_storage_quote(volume_type, region):
            return CatalogPrice(
                amount=0.1,
                currency="USD",
                unit="GB-Mo",
                effective_date="2026-11-01T00:00:00Z",
                description="EBS storage",
                sku="ebs-gp2",
            )

        @staticmethod
        def ebs_storage_monthly(volume_type, size_gib, region, *, iops=None, throughput=None):
            return 0.1 * size_gib

    assert enrich_findings(findings, Pricing())
    finding = next(f for f in findings if f.category == Category.COST_CHANGE)
    assert finding.current_monthly_cost == 10.0
    assert finding.optimized_monthly_cost == 20.0
    assert finding.estimated_monthly_change == 10.0
    assert finding.meta["catalog_pricing"]["after"]["effective_date"] == "2026-11-01T00:00:00Z"


def test_ebs_plan_does_not_price_or_expose_sensitive_or_unknown_inputs(tmp_path):
    changes = [
        _change("aws_ebs_volume", "aws_ebs_volume.sensitive", ["create"], None,
                {"type": "gp2", "size": 123456}),
        _change("aws_ebs_volume", "aws_ebs_volume.unknown", ["create"], None,
                {"type": "gp2", "size": 100}),
    ]
    changes[0]["change"]["after_sensitive"] = {"size": True}
    changes[1]["change"]["after_unknown"] = {"size": True}
    findings = TerraformPlanScanner().scan([_write_plan(tmp_path, changes)])

    class Pricing:
        region = "us-east-1"
        pricing_checked_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def ebs_storage_quote(volume_type, region):
            raise AssertionError("A masked size must not be priced.")

        @staticmethod
        def ebs_storage_monthly(volume_type, size_gib, region, **kwargs):
            raise AssertionError("A masked size must not be priced.")

    enrich_findings(findings, Pricing())
    rows = {finding.resource_name: finding for finding in findings if finding.category == Category.COST_CHANGE}
    assert rows["aws_ebs_volume.sensitive"].optimized_monthly_cost is None
    assert rows["aws_ebs_volume.unknown"].optimized_monthly_cost is None
    assert "123456" not in repr(findings)


def test_ebs_gp2_lifecycle_uses_independent_aws_example_rate(tmp_path):
    class Pricing(PublicCatalogPricing):
        def ebs_storage_quote(self, volume_type, region=None):
            assert volume_type == "gp2"
            return CatalogPrice(0.10, "USD", "GB-Mo", "2026-11-30", "AWS gp2 example", "gp2")

    before = {"type": "gp2", "size": 1000, "availability_zone": "us-east-1a"}
    after = {"type": "gp2", "size": 2000, "availability_zone": "us-east-1a"}
    changes = [
        _change("aws_ebs_volume", "aws_ebs_volume.create", ["create"], None, after),
        _change("aws_ebs_volume", "aws_ebs_volume.update", ["update"], before, after),
        _change("aws_ebs_volume", "aws_ebs_volume.delete", ["delete"], before, None),
        _change("aws_ebs_volume", "aws_ebs_volume.replace", ["delete", "create"], before, after),
    ]
    findings = TerraformPlanScanner().scan([_write_plan(tmp_path, changes)])
    enrich_findings(findings, Pricing(region="us-east-1", offline=True))
    rows = {finding.resource_name: finding for finding in findings if finding.category == Category.COST_CHANGE}
    assert (rows["aws_ebs_volume.create"].current_monthly_cost,
            rows["aws_ebs_volume.create"].optimized_monthly_cost) == (0, 200)
    for action in ("update", "replace"):
        assert (rows[f"aws_ebs_volume.{action}"].current_monthly_cost,
                rows[f"aws_ebs_volume.{action}"].optimized_monthly_cost) == (100, 200)
    assert (rows["aws_ebs_volume.delete"].current_monthly_cost,
            rows["aws_ebs_volume.delete"].optimized_monthly_cost) == (100, 0)


def test_plan_pricing_reports_nat_gateway_fixed_component_only(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_nat_gateway",
                "aws_nat_gateway.public",
                ["create"],
                None,
                {"connectivity_type": "public"},
            )
        ],
    )
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "us-east-1"
        pricing_checked_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def nat_gateway_hourly_quote(region):
            return CatalogPrice(
                amount=0.05,
                currency="USD",
                unit="Hrs",
                effective_date="2026-11-01T00:00:00Z",
                description="NAT gateway hourly",
                sku="nat-hourly",
            )

    assert enrich_findings(findings, Pricing())
    finding = next(f for f in findings if f.category == Category.COST_CHANGE)
    assert finding.current_monthly_cost == 0.0
    assert finding.optimized_monthly_cost == 36.5
    assert "fixed hourly component only" in finding.description
    assert "data processing" in finding.assumptions[1]


def test_nat_plan_does_not_price_regional_or_unknown_availability_as_one_zonal_gateway(tmp_path):
    changes = [
        _change("aws_nat_gateway", "aws_nat_gateway.zonal", ["create"], None,
                {"connectivity_type": "public", "availability_mode": "zonal"}),
        _change("aws_nat_gateway", "aws_nat_gateway.regional", ["create"], None,
                {"connectivity_type": "public", "availability_mode": "regional"}),
        _change("aws_nat_gateway", "aws_nat_gateway.unknown", ["create"], None,
                {"connectivity_type": "public", "availability_mode": None}),
        _change("aws_nat_gateway", "aws_nat_gateway.private", ["create"], None,
                {"connectivity_type": "private", "availability_mode": "zonal"}),
        _change("aws_nat_gateway", "aws_nat_gateway.replacement", ["delete", "create"],
                {"connectivity_type": "public", "availability_mode": "zonal"},
                {"connectivity_type": "public", "availability_mode": "regional"}),
        _change("aws_nat_gateway", "aws_nat_gateway.removed", ["delete"],
                {"connectivity_type": "public", "availability_mode": "zonal"}, None),
        _change("aws_nat_gateway", "aws_nat_gateway.sensitive", ["create"], None,
                {"connectivity_type": "public", "availability_mode": "zonal"}),
    ]
    changes[2]["change"]["after_unknown"] = {"availability_mode": True}
    changes[-1]["change"]["after_sensitive"] = True
    path = _write_plan(tmp_path, changes)
    findings = TerraformPlanScanner().scan([path])

    class Pricing:
        region = "us-east-2"
        pricing_checked_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def nat_gateway_hourly_quote(region):
            return CatalogPrice(0.045, "USD", "Hrs", "2026-11-01", "NAT hourly", "nat-hourly")

    enrich_findings(findings, Pricing())
    rows = {finding.resource_name: finding for finding in findings if finding.category == Category.COST_CHANGE}
    assert rows["aws_nat_gateway.zonal"].optimized_monthly_cost == 32.85
    for name in ("regional", "unknown", "private", "sensitive"):
        assert rows[f"aws_nat_gateway.{name}"].optimized_monthly_cost is None
    assert rows["aws_nat_gateway.replacement"].current_monthly_cost == 32.85
    assert rows["aws_nat_gateway.replacement"].optimized_monthly_cost is None
    assert rows["aws_nat_gateway.removed"].current_monthly_cost == 32.85


def test_plan_pricing_separates_inline_instance_ebs_cost_changes(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_instance",
                "aws_instance.vpn",
                ["update"],
                {
                    "instance_type": "t3a.micro",
                    "root_block_device": [
                        {"volume_type": "gp2", "volume_size": 20}
                    ],
                },
                {
                    "instance_type": "t3a.micro",
                    "root_block_device": [
                        {"volume_type": "gp2", "volume_size": 30}
                    ],
                },
            )
        ],
    )
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "eu-central-1"
        pricing_checked_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def ebs_storage_quote(volume_type, region):
            return CatalogPrice(
                amount=0.1,
                currency="USD",
                unit="GB-Mo",
                effective_date="2026-11-01T00:00:00Z",
                description="EBS storage",
                sku="ebs-gp2",
            )

        @staticmethod
        def ebs_storage_monthly(
            volume_type, size_gib, region, *, iops=None, throughput=None
        ):
            return 0.1 * size_gib

    enrich_findings(findings, Pricing())

    cost_changes = [f for f in findings if f.category == Category.COST_CHANGE]
    assert len(cost_changes) == 1
    finding = cost_changes[0]
    assert finding.resource_type == "aws_ebs_volume"
    assert finding.meta["source_resource_type"] == "aws_instance"
    assert finding.meta["pricing_component"] == "root_block_device"
    assert finding.current_monthly_cost == 2.0
    assert finding.optimized_monthly_cost == 3.0


def test_plan_pricing_counts_elasticache_replication_group_nodes(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_elasticache_replication_group",
                "aws_elasticache_replication_group.app",
                ["update"],
                {
                    "engine": "redis",
                    "node_type": "cache.t3.small",
                    "number_cache_clusters": 1,
                    "cluster_mode": [],
                },
                {
                    "engine": "redis",
                    "node_type": "cache.t3.small",
                    "number_cache_clusters": 2,
                    "cluster_mode": [],
                },
            )
        ],
    )
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "eu-central-1"
        pricing_checked_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def elasticache_on_demand_hourly_quote(node_type, engine, region):
            return CatalogPrice(
                amount=0.038,
                currency="USD",
                unit="Hrs",
                effective_date="2026-11-01T00:00:00Z",
                description="ElastiCache Redis node-hour",
                sku="cache-redis",
            )

    enrich_findings(findings, Pricing())

    finding = next(f for f in findings if f.category == Category.COST_CHANGE)
    assert finding.resource_type == "aws_elasticache_replication_group"
    assert finding.current_monthly_cost == 27.74
    assert finding.optimized_monthly_cost == 55.48
    assert finding.meta["catalog_pricing"]["after"]["quantity"] == 1460


def test_plan_pricing_counts_elasticache_cluster_mode_shards_and_replicas(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_elasticache_replication_group",
                "aws_elasticache_replication_group.clustered",
                ["create"],
                None,
                {
                    "engine": "redis",
                    "node_type": "cache.t3.small",
                    "number_cache_clusters": None,
                    "cluster_mode": [
                        {
                            "num_node_groups": 2,
                            "replicas_per_node_group": 1,
                        }
                    ],
                },
            )
        ],
    )
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "eu-central-1"
        pricing_checked_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def elasticache_on_demand_hourly_quote(node_type, engine, region):
            return CatalogPrice(
                amount=0.038,
                currency="USD",
                unit="Hrs",
                effective_date="2026-11-01T00:00:00Z",
                description="ElastiCache Redis node-hour",
                sku="cache-redis",
            )

    enrich_findings(findings, Pricing())

    finding = next(f for f in findings if f.category == Category.COST_CHANGE)
    assert finding.optimized_monthly_cost == 110.96
    assert finding.meta["catalog_pricing"]["after"]["quantity"] == 2920


def test_plan_pricing_scales_fargate_service_desired_count(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_ecs_task_definition",
                "module.ecs.aws_ecs_task_definition.app",
                ["create"],
                None,
                {
                    "arn": "arn:aws:ecs:eu-central-1:123456789012:task-definition/app:1",
                    "cpu": "512",
                    "memory": "1024",
                    "runtime_platform": [
                        {"cpuArchitecture": "ARM64", "operatingSystemFamily": "LINUX"}
                    ],
                },
            ),
            _change(
                "aws_ecs_service",
                "module.ecs.aws_ecs_service.app",
                ["create"],
                None,
                {
                    "desired_count": 3,
                    "launch_type": "FARGATE",
                    "task_definition": "arn:aws:ecs:eu-central-1:123456789012:task-definition/app:1",
                },
            ),
        ],
        configuration={
            "root_module": {
                "module_calls": {
                    "ecs": {
                        "module": {
                            "resources": [
                                {
                                    "address": "aws_ecs_task_definition.app",
                                    "expressions": {},
                                },
                                {
                                    "address": "aws_ecs_service.app",
                                    "expressions": {
                                        "task_definition": {
                                            "references": [
                                                "aws_ecs_task_definition.app.arn",
                                                "aws_ecs_task_definition.app",
                                            ]
                                        }
                                    },
                                },
                            ]
                        }
                    }
                }
            }
        },
    )
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "eu-central-1"
        pricing_checked_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def fargate_hourly_quote(cpu_units, memory_mib, architecture, region):
            return CatalogPrice(
                amount=(0.03725 * cpu_units / 1024) + (
                    0.00409 * memory_mib / 1024
                ),
                currency="USD",
                unit="Hrs",
                effective_date="2026-11-01T00:00:00Z",
                description="Fargate ARM CPU and memory",
                sku="ecs-arm",
            )

    enrich_findings(findings, Pricing())

    service_finding = next(
        finding
        for finding in findings
        if finding.resource_type == "aws_ecs_service"
    )
    assert service_finding.current_monthly_cost == 0.0
    assert service_finding.optimized_monthly_cost == 49.75
    assert service_finding.meta["catalog_pricing"]["before"] == {
        "resource_present": False, "estimated_monthly_usd": 0.0,
    }
    assert service_finding.meta["catalog_pricing"]["after"]["quantity"] == 2190
    task_definition_finding = next(
        finding
        for finding in findings
        if finding.resource_type == "aws_ecs_task_definition"
    )
    assert task_definition_finding.current_monthly_cost == 0.0
    assert task_definition_finding.optimized_monthly_cost == 0.0


def test_fargate_service_does_not_match_task_definition_by_address_prefix(tmp_path):
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["create"], None,
                {"arn": "arn:app", "cpu": "256", "memory": "512"}),
        _change("aws_ecs_service", "aws_ecs_service.web", ["create"], None,
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:app2"}),
    ], configuration={"root_module": {"resources": [
        {"address": "aws_ecs_service.web", "expressions": {
            "task_definition": {"references": ["aws_ecs_task_definition.app2.arn"]},
        }},
    ]}})

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(0.1, "USD", "Hrs", None, "Fargate", "wrong-task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.optimized_monthly_cost is None


def test_fargate_service_unknown_before_is_not_reported_as_absent(tmp_path):
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["create"], None,
                {"arn": "arn:new", "cpu": "256", "memory": "512"}),
        _change("aws_ecs_service", "aws_ecs_service.web", ["update"],
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:old"},
                {"desired_count": 2, "launch_type": "FARGATE", "task_definition": "arn:new"}),
    ], configuration={"root_module": {"resources": [
        {"address": "aws_ecs_service.web", "expressions": {
            "task_definition": {"references": ["aws_ecs_task_definition.app.arn"]},
        }},
    ]}})

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(0.1, "USD", "Hrs", None, "Fargate", "task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.current_monthly_cost is None
    assert service.meta["catalog_pricing"]["before"] is None
    assert service.optimized_monthly_cost == 146.0


def test_fargate_service_records_separate_before_and_after_task_quotes(tmp_path):
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["update"],
                {"arn": "arn:old", "cpu": "256", "memory": "512"},
                {"arn": "arn:new", "cpu": "512", "memory": "1024"}),
        _change("aws_ecs_service", "aws_ecs_service.web", ["update"],
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:old"},
                {"desired_count": 2, "launch_type": "FARGATE", "task_definition": "arn:new"}),
    ], configuration={"root_module": {"resources": [
        {"address": "aws_ecs_service.web", "expressions": {
            "task_definition": {"references": ["aws_ecs_task_definition.app.arn"]},
        }},
    ]}})

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(cpu / 2560, "USD", "Hrs", None, "Fargate", f"cpu-{cpu}")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    before = service.meta["catalog_pricing"]["before"]
    after = service.meta["catalog_pricing"]["after"]
    assert before["sku"] == "cpu-256" and before["estimated_monthly_usd"] == 73.0
    assert after["sku"] == "cpu-512" and after["estimated_monthly_usd"] == 292.0


def test_fargate_service_never_uses_task_from_another_plan(tmp_path):
    task_dir = tmp_path / "task"
    service_dir = tmp_path / "service"
    task_dir.mkdir()
    service_dir.mkdir()
    task_plan = _write_plan(task_dir, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["create"], None,
                {"arn": "arn:task", "cpu": "256", "memory": "512"}),
    ])
    service_plan = _write_plan(service_dir, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["no-op"],
                {"arn": "arn:task", "cpu": "1024", "memory": "2048"},
                {"arn": "arn:task", "cpu": "1024", "memory": "2048"}),
        _change("aws_ecs_service", "aws_ecs_service.web", ["create"], None,
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:task"}),
    ], configuration={"root_module": {"resources": [
        {"address": "aws_ecs_service.web", "expressions": {
            "task_definition": {"references": ["aws_ecs_task_definition.app.arn"]},
        }},
    ]}})

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(cpu / 2560, "USD", "Hrs", None, "Fargate", f"cpu-{cpu}")

    findings = TerraformPlanScanner().scan([task_plan, service_plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.optimized_monthly_cost == 292.0
    assert service.meta["catalog_pricing"]["after"]["sku"] == "cpu-1024"


def test_fargate_service_scales_unchanged_task_without_reporting_it_as_change(tmp_path):
    task = {"arn": "arn:task", "cpu": "512", "memory": "1024", "region": "us-east-1"}
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "module.api.aws_ecs_task_definition.app",
                ["no-op"], task, task),
        _change("aws_ecs_service", "module.api.aws_ecs_service.app", ["update"],
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:task",
                 "region": "us-east-1"},
                {"desired_count": 3, "launch_type": "FARGATE", "task_definition": "arn:task",
                 "region": "us-east-1"}),
    ])

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            assert (cpu, memory, architecture, region) == (512, 1024, "X86_64", "us-east-1")
            return CatalogPrice(0.2, "USD", "Hrs", None, "Fargate", "task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    assert not any(f.resource_type == "aws_ecs_task_definition" for f in findings)
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.current_monthly_cost == 146.0
    assert service.optimized_monthly_cost == 438.0
    assert service.meta["after_ecs_task_match_status"] == "matched"
    assert service.meta["after_ecs_task_match"]["address"] == "module.api.aws_ecs_task_definition.app"
    assert service.meta["catalog_pricing"]["before"]["quantity"] == 730
    assert service.meta["catalog_pricing"]["after"]["quantity"] == 2190


@pytest.mark.parametrize("region", ["us-east-1", "eu-central-1"])
def test_fargate_unchanged_task_uses_bundled_regional_catalog(tmp_path, region):
    task = {"arn": "arn:task", "cpu": "512", "memory": "1024", "region": region}
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["no-op"], task, task),
        _change("aws_ecs_service", "aws_ecs_service.web", ["update"],
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:task",
                 "region": region},
                {"desired_count": 2, "launch_type": "FARGATE", "task_definition": "arn:task",
                 "region": region}),
    ])
    pricing = PublicCatalogPricing(region=region, cache_dir=tmp_path, offline=True)
    quote = pricing.fargate_hourly_quote(512, 1024, "X86_64", region)
    assert quote is not None
    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, pricing)
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.current_monthly_cost == round(quote.amount * 730, 2)
    assert service.optimized_monthly_cost == round(quote.amount * 1460, 2)
    assert service.meta["catalog_pricing"]["after"]["sku"] == quote.sku


@pytest.mark.parametrize("unknown_region", [False, True])
def test_fargate_duplicate_task_arn_stays_ambiguous_when_region_is_unknown(tmp_path, unknown_region):
    task = {"arn": "arn:task", "cpu": "256", "memory": "512"}
    duplicate = _change("aws_ecs_task_definition", "aws_ecs_task_definition.other",
                        ["create"], None, task)
    if unknown_region:
        duplicate["change"]["after_unknown"] = {"region": True}
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["no-op"], task, task),
        duplicate,
        _change("aws_ecs_service", "aws_ecs_service.web", ["create"], None,
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:task"}),
    ])

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(0.1, "USD", "Hrs", None, "Fargate", "task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.optimized_monthly_cost is None
    assert service.meta["after_ecs_task_match_status"] == "ambiguous"


@pytest.mark.parametrize(("after", "unknown", "before_cost", "after_cost"), [
    ({"arn": "arn:task", "cpu": "512", "memory": "512"}, {}, None, None),
    ({"arn": "arn:task", "cpu": "256", "memory": "512"},
     {"runtime_platform": True}, 73.0, None),
])
def test_fargate_unchanged_task_does_not_guess_inconsistent_or_unknown_values(
    tmp_path, after, unknown, before_cost, after_cost
):
    before = {"arn": "arn:task", "cpu": "256", "memory": "512"}
    task = _change("aws_ecs_task_definition", "aws_ecs_task_definition.app",
                   ["no-op"], before, after)
    task["change"]["after_unknown"] = unknown
    plan = _write_plan(tmp_path, [
        task,
        _change("aws_ecs_service", "aws_ecs_service.web", ["update"],
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:task"},
                {"desired_count": 2, "launch_type": "FARGATE", "task_definition": "arn:task"}),
    ])

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(0.1, "USD", "Hrs", None, "Fargate", "task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.current_monthly_cost == before_cost
    assert service.optimized_monthly_cost == after_cost
    assert service.meta["after_ecs_task_match_status"] == "matched-incomplete-task-values"


def test_fargate_service_uses_each_task_revision_and_its_own_region(tmp_path):
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.old", ["delete"],
                {"arn": "arn:old", "cpu": "256", "memory": "512", "region": "us-east-1"},
                None),
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.new", ["create"], None,
                {"arn": "arn:new", "cpu": "512", "memory": "1024", "region": "us-east-1"}),
        _change("aws_ecs_service", "aws_ecs_service.web", ["update"],
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:old",
                 "region": "us-east-1"},
                {"desired_count": 2, "launch_type": "FARGATE", "region": "us-east-1",
                 "task_definition": "arn:new"}),
    ], configuration={"root_module": {"resources": [
        {"address": "aws_ecs_service.web", "expressions": {
            "task_definition": {"references": ["aws_ecs_task_definition.new.arn"]},
        }},
    ]}})

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            assert region == "us-east-1"
            return CatalogPrice(cpu / 2560, "USD", "Hrs", None, "Fargate", f"cpu-{cpu}")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.current_monthly_cost == 73.0
    assert service.optimized_monthly_cost == 292.0
    assert service.meta["catalog_pricing"]["before"]["sku"] == "cpu-256"
    assert service.meta["catalog_pricing"]["after"]["sku"] == "cpu-512"
    assert service.meta["catalog_pricing"]["region"] == "us-east-1"


def test_fargate_service_deletion_reports_absent_after(tmp_path):
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["delete"],
                {"arn": "arn:old", "cpu": "256", "memory": "512"}, None),
        _change("aws_ecs_service", "aws_ecs_service.web", ["delete"],
                {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:old"},
                None),
    ])

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(0.1, "USD", "Hrs", None, "Fargate", "task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.current_monthly_cost == 73.0
    assert service.optimized_monthly_cost == 0.0
    assert service.meta["catalog_pricing"]["after"] == {
        "resource_present": False, "estimated_monthly_usd": 0.0,
    }


@pytest.mark.parametrize("extra_reference", [
    None,
    "aws_ecs_task_definition.other.arn",
    "var.use_app",
])
def test_fargate_service_does_not_guess_when_expression_has_other_dependencies(
    tmp_path, extra_reference
):
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", f"aws_ecs_task_definition.{name}", ["create"], None,
                {"cpu": "256", "memory": "512"})
        for name in ("app", "other")
    ] + [
        _change("aws_ecs_service", "aws_ecs_service.web", ["create"], None,
                {"desired_count": 1, "launch_type": "FARGATE"}),
    ], configuration={"root_module": {"resources": [
        {"address": "aws_ecs_service.web", "expressions": {
            "task_definition": {"references": [
                reference for reference in ("aws_ecs_task_definition.app.arn", extra_reference)
                if reference is not None
            ]},
        }},
    ]}})

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(0.1, "USD", "Hrs", None, "Fargate", "task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.optimized_monthly_cost is None


def test_fargate_service_does_not_match_task_in_another_region(tmp_path):
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["create"], None,
                {"arn": "arn:task", "cpu": "256", "memory": "512", "region": "us-east-1"}),
        _change("aws_ecs_service", "aws_ecs_service.web", ["create"], None,
                {"desired_count": 1, "launch_type": "FARGATE", "region": "eu-west-1",
                 "task_definition": "arn:task"}),
    ], configuration={"root_module": {"resources": [
        {"address": "aws_ecs_service.web", "expressions": {
            "task_definition": {"references": ["aws_ecs_task_definition.app.arn"]},
        }},
    ]}})

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(0.1, "USD", "Hrs", None, "Fargate", "task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.optimized_monthly_cost is None


@pytest.mark.parametrize(("service_values", "platform", "unknown"), [
    ({"desired_count": 1, "capacity_provider_strategy": [{"capacity_provider": "FARGATE_SPOT"}]}, [], {}),
    ({"desired_count": 1, "launch_type": "FARGATE"}, [{"operating_system_family": "WINDOWS_SERVER_2022_CORE"}], {}),
    ({"desired_count": 1, "launch_type": "FARGATE"}, [], {"runtime_platform": True}),
    ({"desired_count": 1, "launch_type": "FARGATE"}, [], {"region": True}),
    ({"desired_count": 1, "launch_type": "FARGATE"}, [], {"cpu": True}),
])
def test_fargate_service_does_not_assume_unsupported_or_unknown_configuration(
    tmp_path, service_values, platform, unknown
):
    task = _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["create"], None,
                   {"arn": "arn:task", "cpu": "256", "memory": "512", "runtime_platform": platform})
    task["change"]["after_unknown"] = unknown
    plan = _write_plan(tmp_path, [
        task,
        _change("aws_ecs_service", "aws_ecs_service.web", ["create"], None,
                {**service_values, "task_definition": "arn:task"}),
    ], configuration={"root_module": {"resources": [
        {"address": "aws_ecs_service.web", "expressions": {
            "task_definition": {"references": ["aws_ecs_task_definition.app.arn"]},
        }},
    ]}})

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(0.1, "USD", "Hrs", None, "Fargate", "task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert service.optimized_monthly_cost is None


@pytest.mark.parametrize("unknown_field", [
    "task_definition", "desired_count", "launch_type", "capacity_provider_strategy", "region",
])
def test_fargate_service_does_not_price_unknown_planned_fields(tmp_path, unknown_field):
    service = _change("aws_ecs_service", "aws_ecs_service.web", ["create"], None,
                      {"desired_count": 1, "launch_type": "FARGATE", "task_definition": "arn:task"})
    service["change"]["after_unknown"] = {unknown_field: True}
    plan = _write_plan(tmp_path, [
        _change("aws_ecs_task_definition", "aws_ecs_task_definition.app", ["create"], None,
                {"arn": "arn:task", "cpu": "256", "memory": "512"}),
        service,
    ])

    class Pricing:
        region = "eu-central-1"
        def available(self):
            return True
        def fargate_hourly_quote(self, cpu, memory, architecture, region):
            return CatalogPrice(0.1, "USD", "Hrs", None, "Fargate", "task")

    findings = TerraformPlanScanner().scan([plan])
    enrich_findings(findings, Pricing())
    finding = next(f for f in findings if f.resource_type == "aws_ecs_service")
    assert finding.optimized_monthly_cost is None


def test_terragrunt_generated_mock_plan_is_an_offline_regression_fixture():
    plan_path = (
        Path(__file__).parent
        / "fixtures"
        / "terraform"
        / "terragrunt-mock-plan.json"
    )
    scanner = TerraformPlanScanner()
    findings = scanner.scan([plan_path])

    class FixturePricing:
        region = "eu-central-1"
        source_name = "Deterministic test prices"
        pricing_checked_at = None
        catalog_published_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def on_demand_monthly(instance_type, region=None):
            return None

        @staticmethod
        def fargate_hourly_quote(cpu_units, memory_mib, architecture, region):
            assert (cpu_units, memory_mib, architecture) == (256, 512, "X86_64")
            return CatalogPrice(
                amount=0.014195,
                currency="USD",
                unit="Hrs",
                effective_date="2026-11-01T00:00:00Z",
                description="Fixture Fargate CPU and memory price",
                sku="fixture-fargate-x86",
            )

    enrich_findings(findings, FixturePricing())

    assert scanner.unsupported_resource_changes == 0
    assert len(findings) == 30

    service = next(f for f in findings if f.resource_type == "aws_ecs_service")
    task_definition = next(
        f for f in findings if f.resource_type == "aws_ecs_task_definition"
    )
    assert service.optimized_monthly_cost is None
    assert service.meta["catalog_pricing"]["after"] is None
    assert task_definition.current_monthly_cost == 0.0
    assert task_definition.optimized_monthly_cost == 0.0

    log_group = next(
        f for f in findings if f.resource_type == "aws_cloudwatch_log_group"
    )
    assert log_group.current_monthly_cost is None
    assert log_group.optimized_monthly_cost is None
    assert log_group.meta["pricing_support"] == "usage-based-unpriced"

    nat_usage = next(
        f
        for f in findings
        if f.resource_type == "aws_nat_gateway"
        and "adds recurring cost" in f.title
    )
    assert nat_usage.current_monthly_cost is None
    assert nat_usage.optimized_monthly_cost is None

    no_direct_charge = [
        f
        for f in findings
        if f.meta.get("pricing_support") == "no-direct-charge"
    ]
    assert no_direct_charge
    assert all(f.meta["documentation_url"].startswith("https://") for f in no_direct_charge)


def test_plan_pricing_prices_one_fargate_task_from_cpu_and_memory(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_ecs_task_definition",
                "aws_ecs_task_definition.app",
                ["create"],
                None,
                {
                    "cpu": "512",
                    "memory": "1024",
                    "runtime_platform": [
                        {
                            "cpuArchitecture": "ARM64",
                            "operatingSystemFamily": "LINUX",
                        }
                    ],
                },
            )
        ],
    )
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "eu-central-1"
        pricing_checked_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def fargate_hourly_quote(
            cpu_units, memory_mib, architecture, region
        ):
            assert architecture == "ARM64"
            return CatalogPrice(
                amount=(0.03725 * 0.5) + (0.00409),
                currency="USD",
                unit="Hrs",
                effective_date="2026-11-01T00:00:00Z",
                description="Fargate ARM CPU and memory",
                sku="ecs-arm",
            )

    enrich_findings(findings, Pricing())

    finding = next(
        finding
        for finding in findings
        if finding.resource_type == "aws_ecs_task_definition"
    )
    assert finding.current_monthly_cost == 0.0
    assert finding.optimized_monthly_cost == 0.0
    assert finding.meta["pricing_support"] == "no-direct-charge"
    assert finding.meta["documentation_url"] == "https://aws.amazon.com/ecs/pricing/"
    assert finding.meta["after_ecs_cpu_units"] == 512
    assert finding.meta["after_ecs_memory_mib"] == 1024


def test_plan_pricing_leaves_unknown_elasticache_node_count_unpriced(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_elasticache_replication_group",
                "aws_elasticache_replication_group.unknown",
                ["create"],
                None,
                {
                    "engine": "redis",
                    "node_type": "cache.t3.small",
                    "number_cache_clusters": None,
                    "cluster_mode": [{}],
                },
            )
        ],
    )
    findings = TerraformPlanScanner().scan([plan_path])

    class Pricing:
        region = "eu-central-1"

        @staticmethod
        def available():
            return True

        @staticmethod
        def elasticache_on_demand_hourly_quote(node_type, engine, region):
            raise AssertionError("pricing must not run when node count is unknown")

    enrich_findings(findings, Pricing())

    finding = next(f for f in findings if f.category == Category.COST_CHANGE)
    assert finding.current_monthly_cost == 0.0
    assert finding.optimized_monthly_cost is None


def test_plan_scanner_counts_only_changed_unsupported_aws_resources(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change("aws_unsupported", "aws_unsupported.example", ["update"], {}, {}),
            _change("aws_also_unsupported", "aws_also_unsupported.example", ["no-op"], {}, {}),
        ],
    )
    scanner = TerraformPlanScanner()

    findings = scanner.scan([plan_path])
    assert scanner.unsupported_resource_changes == 1
    assert len(findings) == 1
    assert findings[0].title == "No price model for 'aws_unsupported.example'"
    assert findings[0].current_monthly_cost is None


def test_plan_scanner_marks_iam_as_no_direct_charge_not_unsupported(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_iam_role",
                "aws_iam_role.application",
                ["create"],
                None,
                {"name": "application-role"},
            )
        ],
    )
    scanner = TerraformPlanScanner()

    findings = scanner.scan([plan_path])

    assert scanner.unsupported_resource_changes == 0
    assert len(findings) == 1
    assert findings[0].current_monthly_cost == 0.0
    assert findings[0].optimized_monthly_cost == 0.0
    assert findings[0].meta["pricing_support"] == "no-direct-charge"
    assert "evaluated separately" in findings[0].description
    assert findings[0].meta["documentation_url"] == "https://aws.amazon.com/iam/faqs/"
    assert findings[0].meta["documentation_url"] in findings[0].description


def test_plan_scanner_marks_network_and_cluster_resources_as_no_direct_charge(
    tmp_path,
):
    resource_types = [
        "aws_ecs_cluster",
        "aws_ecs_task_definition",
        "aws_elasticache_subnet_group",
        "aws_internet_gateway",
        "aws_route_table",
        "aws_route_table_association",
        "aws_security_group",
        "aws_subnet",
        "aws_vpc",
    ]
    plan_path = _write_plan(
        tmp_path,
        [
            _change(resource_type, f"{resource_type}.demo", ["create"], None, {})
            for resource_type in resource_types
        ],
    )
    scanner = TerraformPlanScanner()

    findings = scanner.scan([plan_path])

    assert scanner.unsupported_resource_changes == 0
    assert len(findings) == len(resource_types)
    assert all(f.meta["pricing_support"] == "no-direct-charge" for f in findings)
    assert all(f.current_monthly_cost == 0.0 for f in findings)
    assert all(f.optimized_monthly_cost == 0.0 for f in findings)
    assert all(f.meta["documentation_url"].startswith("https://") for f in findings)
    assert all(f.meta["documentation_url"] in f.evidence for f in findings)
    assert (
        next(f for f in findings if f.resource_type == "aws_ecs_cluster")
        .meta["documentation_url"]
        == "https://aws.amazon.com/ecs/pricing/"
    )


def test_flow_log_plan_reports_unknown_usage_cost(tmp_path):
    plan_path = _write_plan(tmp_path, [
        _change("aws_flow_log", "aws_flow_log.demo", ["create"], None, {}),
    ])
    findings = TerraformPlanScanner().scan([plan_path])

    assert len(findings) == 1
    assert findings[0].current_monthly_cost is None
    assert findings[0].optimized_monthly_cost is None
    assert findings[0].meta["pricing_support"] == "usage-based-unpriced"
    assert "vended" in findings[0].description.lower()
    assert "flow-logs-pricing" in findings[0].meta["documentation_url"]


def test_cloudwatch_log_group_is_supported_but_usage_based_without_volume(
    tmp_path,
):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_cloudwatch_log_group",
                "aws_cloudwatch_log_group.flow_logs",
                ["create"],
                None,
                {"name": "/mock/flow-logs", "retention_in_days": 7},
            )
        ],
    )
    scanner = TerraformPlanScanner()

    findings = scanner.scan([plan_path])

    assert scanner.unsupported_resource_changes == 0
    assert len(findings) == 1
    assert findings[0].current_monthly_cost is None
    assert findings[0].optimized_monthly_cost is None
    assert findings[0].meta["pricing_support"] == "usage-based-unpriced"
    assert "ingested" in findings[0].description.lower()
    assert findings[0].meta["documentation_url"] in findings[0].evidence


def test_eip_plan_change_uses_public_ipv4_hourly_price(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_eip",
                "aws_eip.nat",
                ["create"],
                None,
                {
                    "domain": "vpc",
                    "customer_owned_ipv4_pool": None,
                    "public_ipv4_pool": None,
                },
            )
        ],
        configuration={
            "root_module": {
                "resources": [
                    {
                        "address": "aws_eip.nat",
                        "type": "aws_eip",
                        "expressions": {"domain": {"constant_value": "vpc"}},
                    }
                ]
            }
        },
    )
    scanner = TerraformPlanScanner()
    findings = scanner.scan([plan_path])

    class Pricing:
        region = "eu-central-1"
        source_name = "AWS public Price List catalog"
        catalog_published_at = "2026-11-20T03:48:50Z"
        pricing_checked_at = None

        @staticmethod
        def available():
            return True

        @staticmethod
        def public_ipv4_hourly_quote(region):
            assert region == "eu-central-1"
            return CatalogPrice(
                amount=0.005,
                currency="USD",
                unit="Hrs",
                effective_date="2026-11-17T00:00:00Z",
                description="Public IPv4 address hourly charge",
                sku="public-ipv4",
                source="AWS public Price List catalog",
            )

    enrich_findings(findings, Pricing())

    assert scanner.unsupported_resource_changes == 0
    assert findings[0].current_monthly_cost == 0.0
    assert findings[0].optimized_monthly_cost == 3.65
    assert findings[0].meta["catalog_pricing"]["after"]["quantity"] == 730


def test_eip_unknown_configured_pool_remains_unpriced(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_eip",
                "aws_eip.dynamic",
                ["create"],
                None,
                {
                    "customer_owned_ipv4_pool": None,
                    "public_ipv4_pool": None,
                },
            )
        ],
        configuration={
            "root_module": {
                "resources": [
                    {
                        "address": "aws_eip.dynamic",
                        "type": "aws_eip",
                        "expressions": {
                            "public_ipv4_pool": {"references": ["var.public_pool"]}
                        },
                    }
                ]
            }
        },
    )
    scanner = TerraformPlanScanner()
    findings = scanner.scan([plan_path])

    class Pricing:
        region = "eu-central-1"

        @staticmethod
        def available():
            return True

        @staticmethod
        def public_ipv4_hourly_quote(region):
            raise AssertionError("an unknown custom pool must not be priced")

    enrich_findings(findings, Pricing())

    assert scanner.unsupported_resource_changes == 0
    assert findings[0].optimized_monthly_cost is None


def test_eip_customer_owned_pool_is_free_and_custom_pool_stays_unknown(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_eip",
                "aws_eip.customer_owned",
                ["create"],
                None,
                {
                    "customer_owned_ipv4_pool": "pool-customer-owned",
                    "public_ipv4_pool": None,
                },
            ),
            _change(
                "aws_eip",
                "aws_eip.custom_pool",
                ["create"],
                None,
                {
                    "customer_owned_ipv4_pool": None,
                    "public_ipv4_pool": "custom-pool",
                },
            ),
        ],
    )
    scanner = TerraformPlanScanner()
    findings = scanner.scan([plan_path])

    class Pricing:
        region = "eu-central-1"
        source_name = "AWS public Price List catalog"
        catalog_published_at = "2026-11-20T03:48:50Z"
        pricing_checked_at = None

        def __init__(self):
            self.quote_calls = 0

        @staticmethod
        def available():
            return True

        def public_ipv4_hourly_quote(self, region):
            self.quote_calls += 1
            return CatalogPrice(
                amount=0.005,
                currency="USD",
                unit="Hrs",
                effective_date="2026-11-17T00:00:00Z",
                description="Public IPv4 address hourly charge",
                sku="public-ipv4",
                source="AWS public Price List catalog",
            )

    pricing = Pricing()
    enrich_findings(findings, pricing)
    findings_by_name = {finding.resource_name: finding for finding in findings}

    assert scanner.unsupported_resource_changes == 0
    assert findings_by_name["aws_eip.customer_owned"].optimized_monthly_cost == 0.0
    assert findings_by_name["aws_eip.custom_pool"].optimized_monthly_cost is None
    assert pricing.quote_calls == 0


def test_plan_scanner_discovers_unit_plans_and_skips_generated_caches(tmp_path):
    root = tmp_path / "live"
    first = root / "units" / "api" / "plan.json"
    second = root / "units" / "database" / "database.plan.json"
    cached = root / ".terragrunt-cache" / "module" / "plan.json"
    for path in (first, second, cached):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"format_version": "1.2", "resource_changes": []}),
            encoding="utf-8",
        )

    scanner = TerraformPlanScanner()
    assert scanner.scan([root]) == []
    assert scanner.plan_files == [first.resolve(), second.resolve()]


def test_plan_scanner_keeps_unknown_prices_unset(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_instance",
                "aws_instance.api",
                ["update"],
                {"instance_type": "t3.small"},
                {"instance_type": None},
            )
        ],
    )

    finding = TerraformPlanScanner().scan([plan_path])[0]

    class Pricing:
        region = "us-east-1"

        @staticmethod
        def available():
            return True

        @staticmethod
        def on_demand_monthly(instance_type, region=None):
            return 10.0 if instance_type == "t3.small" else None

    enrich_findings([finding], Pricing())
    assert finding.current_monthly_cost == 10.0
    assert finding.optimized_monthly_cost is None
    assert finding.estimated_monthly_change is None


def test_scan_plan_cli_supports_markdown_and_cost_threshold(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_instance",
                "aws_instance.api",
                ["update"],
                {"instance_type": "t3.small"},
                {"instance_type": "t3.medium"},
            )
        ],
    )

    markdown = CliRunner().invoke(
        app,
        [
            "scan-plan",
            str(plan_path),
            "--skip-pricing",
            "--format",
            "markdown",
        ],
    )
    assert markdown.exit_code == 0
    assert "# OptimizeMyCosts plan review" in markdown.output

    threshold = CliRunner().invoke(
        app,
        [
            "scan-plan",
            str(plan_path),
            "--pricing-source",
            "public",
            "--fail-on-cost-increase",
            "999999",
        ],
    )
    assert threshold.exit_code == 0


def test_scan_plan_cli_emits_json_scope_and_checked_time_fields(tmp_path):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_instance",
                "aws_instance.api",
                ["update"],
                {"instance_type": "t3.small"},
                {"instance_type": "t3.medium"},
            )
        ],
    )

    result = CliRunner().invoke(
        app,
        ["scan-plan", str(plan_path.parent), "--skip-pricing", "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["scan_mode"] == "terraform-plan-json"
    assert payload["plan_files"] == ["plan.json"]
    assert payload["pricing_checked_at"] is None
    assert payload["findings"][0]["estimated_monthly_change"] is None


def test_scan_plan_cli_reports_price_api_failures_without_raw_error_details(tmp_path, monkeypatch):
    plan_path = _write_plan(
        tmp_path,
        [
            _change(
                "aws_instance",
                "aws_instance.api",
                ["update"],
                {"instance_type": "t3.small"},
                {"instance_type": "t3.medium"},
            )
        ],
    )

    class BrokenPricing:
        def __init__(self, region, profile):
            self.region = region
            self.pricing_checked_at = None
            self.pricing_errors = {"AmazonEC2"}

        @staticmethod
        def available():
            return True

        @staticmethod
        def on_demand_hourly_quote(instance_type, region):
            return None

    monkeypatch.setattr("optimizemycosts.cli.AWSPricing", BrokenPricing)
    result = CliRunner().invoke(
        app,
        ["scan-plan", str(plan_path), "--pricing-source", "api", "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert "Some AWS Price List queries failed (AmazonEC2)" in payload["pricing_note"]
    assert "Unknown prices remain unset" in payload["pricing_note"]


def test_public_catalog_warning_reports_bundled_snapshot_fallback():
    pricing = PublicCatalogPricing(region="eu-central-1")
    pricing.pricing_errors.add("PublicCatalogBundledFallback")
    pricing.catalog_published_at = "2026-11-21T00:48:16Z"

    warning = _pricing_query_warning(pricing)

    assert "using the bundled snapshot" in warning
    assert "2026-11-21T00:48:16Z" in warning
    assert "no usable cached catalog was available" not in warning


def test_repository_demo_plan_is_scanable_and_has_supported_and_unknown_resources():
    demo_path = Path(__file__).parents[1] / "examples" / "terraform-plan.json"
    findings = TerraformPlanScanner().scan([demo_path])

    cost_changes = [
        finding
        for finding in findings
        if finding.category == Category.COST_CHANGE
        and finding.resource_type
        in {
            "aws_instance",
            "aws_ebs_volume",
            "aws_nat_gateway",
            "aws_elasticache_replication_group",
            "aws_ecs_task_definition",
        }
    ]
    assert len(cost_changes) == 5
    assert any(finding.resource_type == "aws_instance" for finding in cost_changes)
    assert any(finding.resource_type == "aws_nat_gateway" for finding in cost_changes)
    assert any(
        finding.resource_type == "aws_elasticache_replication_group"
        for finding in cost_changes
    )
    assert any(
        finding.resource_type == "aws_wafv2_web_acl"
        and finding.current_monthly_cost is None
        for finding in findings
    )


def test_plan_scanner_rejects_non_terraform_json(tmp_path):
    plan_path = tmp_path / "invalid.json"
    plan_path.write_text('{"format_version":"2.0","resource_changes":[]}', encoding="utf-8")

    try:
        TerraformPlanScanner().scan([plan_path])
    except ValueError as exc:
        assert "Unsupported Terraform plan JSON format" in str(exc)
    else:
        raise AssertionError("invalid format must be rejected")

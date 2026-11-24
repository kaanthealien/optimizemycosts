import json
from datetime import datetime, timezone
from pathlib import Path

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
    assert service_finding.meta["catalog_pricing"]["after"]["quantity"] == 2190
    task_definition_finding = next(
        finding
        for finding in findings
        if finding.resource_type == "aws_ecs_task_definition"
    )
    assert task_definition_finding.current_monthly_cost == 0.0
    assert task_definition_finding.optimized_monthly_cost == 0.0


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
    assert service.optimized_monthly_cost == 10.36
    assert service.meta["catalog_pricing"]["after"]["quantity"] == 730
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
        "aws_flow_log",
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
    assert (
        next(f for f in findings if f.resource_type == "aws_flow_log")
        .meta["documentation_url"]
        == "https://docs.aws.amazon.com/vpc/latest/userguide/flow-logs.html#flow-logs-pricing"
    )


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
        ["scan-plan", str(plan_path), "--json"],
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

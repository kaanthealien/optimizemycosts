"""A name prefix must never be treated as evidence of a zero price."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.declarative import load_categories
from optimizemycosts.pricing.no_direct_charge import (
    IAM_NO_DIRECT_CHARGE_RESOURCES,
    is_iam_no_direct_charge,
)
from optimizemycosts.scanner.model_coverage import resource_model_coverage
from optimizemycosts.scanner.terraform import TerraformPlanScanner

SPECS_DIR = Path(__file__).resolve().parent.parent / "specs"
UNREVIEWED_IAM = "aws_iam_future_feature"


def _plan(tmp_path, resource_type, address):
    plan = {
        "format_version": "1.2",
        "resource_changes": [{
            "address": address, "mode": "managed", "type": resource_type,
            "name": address.split(".")[-1], "provider_name": "registry.terraform.io/hashicorp/aws",
            "change": {"actions": ["create"], "before": None, "after": {"name": "x"}},
        }],
    }
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    return path


def test_allowlist_is_explicit_and_rejects_unreviewed_iam_types():
    assert is_iam_no_direct_charge("aws_iam_role")
    assert not is_iam_no_direct_charge(UNREVIEWED_IAM)
    assert not is_iam_no_direct_charge("aws_iam_")
    assert all(name.startswith("aws_iam_") for name in IAM_NO_DIRECT_CHARGE_RESOURCES)


def test_plan_scan_does_not_report_unreviewed_iam_type_as_free(tmp_path):
    scanner = TerraformPlanScanner()
    findings = scanner.scan([_plan(tmp_path, UNREVIEWED_IAM, f"{UNREVIEWED_IAM}.x")])
    assert scanner.unsupported_resource_changes == 1
    assert len(findings) == 1
    assert findings[0].current_monthly_cost is None
    assert findings[0].meta.get("pricing_support") != "no-direct-charge"


def test_plan_scan_still_marks_reviewed_iam_type_no_direct_charge(tmp_path):
    findings = TerraformPlanScanner().scan([_plan(tmp_path, "aws_iam_role", "aws_iam_role.x")])
    assert findings[0].current_monthly_cost == 0.0
    assert findings[0].meta["pricing_support"] == "no-direct-charge"


@pytest.mark.parametrize("resource_type", [
    "aws_ec2_tag", "aws_eks_access_entry", "aws_eks_pod_identity_association",
    "aws_eks_access_policy_association",
    "aws_cloudwatch_event_connection",
    "aws_scheduler_schedule_group", "aws_acm_certificate_validation",
    "aws_elasticache_user", "aws_elasticache_user_group_association",
    "aws_redshift_subnet_group", "aws_dms_endpoint", "aws_secretsmanager_secret_policy",
    "aws_msk_configuration", "aws_memorydb_user",
    "aws_wafv2_web_acl_association", "aws_batch_job_queue", "aws_db_proxy_target",
    "aws_db_proxy_default_target_group", "aws_db_proxy_endpoint",
    "aws_customer_gateway",
    "aws_vpn_gateway", "aws_vpn_gateway_attachment", "aws_vpn_gateway_route_propagation",
    "aws_ecs_cluster_capacity_providers", "aws_ecs_task_set", "aws_placement_group",
    "aws_cloudwatch_log_stream", "aws_cloudwatch_log_delivery_source",
    "aws_cloudwatch_log_delivery_destination", "aws_cloudwatch_log_delivery",
    "aws_apigatewayv2_route", "aws_apigatewayv2_route_response",
    "aws_apigatewayv2_integration", "aws_apigatewayv2_integration_response",
    "aws_appsync_datasource", "aws_secretsmanager_secret_rotation",
    "aws_msk_scram_secret_association", "aws_ram_resource_association",
    "aws_opensearchserverless_security_policy", "aws_networkfirewall_rule_group",
    "aws_networkfirewall_resource_policy",
    "aws_batch_compute_environment", "aws_vpc_security_group_rules_exclusive",
    "aws_secretsmanager_secret_version", "aws_appconfig_application", "aws_appconfig_environment",
    "aws_appconfig_configuration_profile", "aws_appconfig_deployment_strategy",
    "aws_ecr_pull_through_cache_rule", "aws_cloudfront_origin_access_control",
    "aws_cloudfront_response_headers_policy", "aws_cloudwatch_event_permission",
    "aws_networkfirewall_logging_configuration", "aws_globalaccelerator_listener",
    "aws_organizations_policy", "aws_ssoadmin_permission_set", "aws_identitystore_group",
    "aws_ram_resource_share", "aws_ram_principal_association",
    "aws_backup_vault", "aws_backup_plan", "aws_backup_selection",
    "aws_ce_anomaly_monitor", "aws_ce_anomaly_subscription",
    "aws_ecr_registry_policy", "aws_cloudfront_origin_access_identity",
    "aws_api_gateway_deployment", "aws_glue_registry", "aws_budgets_budget",
    "aws_ec2_transit_gateway", "aws_codestarconnections_connection",
    "aws_grafana_workspace_service_account_token",
])
def test_plan_scan_marks_remaining_explicit_free_families_no_direct_charge(tmp_path, resource_type):
    findings = TerraformPlanScanner().scan([_plan(tmp_path, resource_type, f"{resource_type}.x")])
    assert findings[0].current_monthly_cost == 0.0
    assert findings[0].meta["pricing_support"] == "no-direct-charge"


def test_static_estimate_keeps_unreviewed_iam_type_unknown(tmp_path):
    (tmp_path / "main.tf").write_text(
        f'resource "aws_iam_role" "role" {{}}\nresource "{UNREVIEWED_IAM}" "x" {{}}\n'
    )
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    rows = {row["address"]: row for row in json.loads(result.stdout)["resources"]}
    assert rows["aws_iam_role.role"]["status"] == "no-direct-charge"
    unknown = rows[f"{UNREVIEWED_IAM}.x"]
    assert unknown["monthly_usd"] is None
    assert unknown["status"] != "no-direct-charge"


def test_static_estimate_with_builtin_specs_keeps_unreviewed_iam_unknown(tmp_path):
    (tmp_path / "main.tf").write_text(f'resource "{UNREVIEWED_IAM}" "x" {{}}\n')
    result = CliRunner().invoke(
        app, ["estimate", str(tmp_path), "--pricing-source", "aws-regional",
              "--offline", "--specs", "--json"],
    )
    rows = {row["address"]: row for row in json.loads(result.stdout)["resources"]}
    assert rows[f"{UNREVIEWED_IAM}.x"]["monthly_usd"] is None


def test_categories_yaml_has_no_prefix_rules_and_excludes_asg():
    categories = load_categories(SPECS_DIR / "_categories.yaml")
    assert categories.prefixes == ()
    assert categories.matches("aws_iam_role")
    assert not categories.matches(UNREVIEWED_IAM)
    # The group is free but the instances it launches are billed.
    assert not categories.matches("aws_autoscaling_group")
    assert {r for r in categories.exact if r.startswith("aws_iam_")} == set(
        IAM_NO_DIRECT_CHARGE_RESOURCES
    )


def test_coverage_does_not_count_unreviewed_iam_type_as_no_direct_charge(tmp_path):
    schema = tmp_path / "schema.json"
    names = ["aws_iam_role", UNREVIEWED_IAM]
    schema.write_text(json.dumps({
        "format_version": "1.0", "provider_schemas": {
            "registry.terraform.io/hashicorp/aws": {
                "resource_schemas": {name: {"block": {}} for name in names},
            }
        },
    }))
    report = resource_model_coverage(schema, SPECS_DIR, "6.74.0")
    rows = {row["resource_type"]: row for row in report["resources"]}
    assert rows["aws_iam_role"]["status"] == "no_direct_charge_unverified"
    assert rows[UNREVIEWED_IAM]["status"] == "unsupported"
    assert rows[UNREVIEWED_IAM]["static_estimate"] == "unknown"
    assert rows[UNREVIEWED_IAM]["plan_review"] == "unknown"


@pytest.mark.parametrize("resource_type", [
    "aws_cloudwatch_event_bus", "aws_cloudwatch_event_api_destination", "aws_apigatewayv2_api",
    "aws_apigatewayv2_stage", "aws_s3_bucket_inventory", "aws_s3_bucket_analytics_configuration",
    "aws_ec2_transit_gateway_vpc_attachment",
])
def test_billed_types_are_not_listed_as_free(resource_type):
    from optimizemycosts.pricing.no_direct_charge import FAMILY_NO_DIRECT_CHARGE_RESOURCES

    assert resource_type not in FAMILY_NO_DIRECT_CHARGE_RESOURCES

"""Explicit IAM resource types with a documented no-direct-charge classification.

A name prefix is not evidence of a price. Only the resource types listed here
are treated as having no direct AWS service charge; any other ``aws_iam_*``
type stays unknown until it is reviewed and added with evidence.
"""

IAM_DOCUMENTATION_URL = "https://aws.amazon.com/iam/faqs/"

# AWS IAM FAQ: "IAM is a feature of your AWS account offered at no additional
# charge." Types introduced after the reviewed provider releases, such as
# aws_iam_organizations_features and aws_iam_outbound_web_identity_federation,
# are intentionally absent because no independent pricing evidence was reviewed.
IAM_NO_DIRECT_CHARGE_RESOURCES = frozenset({
    "aws_iam_access_key",
    "aws_iam_account_alias",
    "aws_iam_account_password_policy",
    "aws_iam_group",
    "aws_iam_group_membership",
    "aws_iam_group_policies_exclusive",
    "aws_iam_group_policy",
    "aws_iam_group_policy_attachment",
    "aws_iam_group_policy_attachments_exclusive",
    "aws_iam_instance_profile",
    "aws_iam_openid_connect_provider",
    "aws_iam_policy",
    "aws_iam_policy_attachment",
    "aws_iam_role",
    "aws_iam_role_policies_exclusive",
    "aws_iam_role_policy",
    "aws_iam_role_policy_attachment",
    "aws_iam_role_policy_attachments_exclusive",
    "aws_iam_saml_provider",
    "aws_iam_security_token_service_preferences",
    "aws_iam_server_certificate",
    "aws_iam_service_linked_role",
    "aws_iam_service_specific_credential",
    "aws_iam_signing_certificate",
    "aws_iam_user",
    "aws_iam_user_group_membership",
    "aws_iam_user_login_profile",
    "aws_iam_user_policies_exclusive",
    "aws_iam_user_policy",
    "aws_iam_user_policy_attachment",
    "aws_iam_user_policy_attachments_exclusive",
    "aws_iam_user_ssh_key",
    "aws_iam_virtual_mfa_device",
})


def is_iam_no_direct_charge(resource_type: str) -> bool:
    return resource_type in IAM_NO_DIRECT_CHARGE_RESOURCES


# Configuration-only resource families. Each family is backed by the AWS pricing page that lists
# the service's billed dimensions; none of these resources is a billed dimension. Types whose
# configuration can create billed usage (metric filters publish custom metrics, EFS backup
# policies enable AWS Backup, Route 53 records serve billed queries) are deliberately absent.
_FAMILIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "VPC networking configuration has no direct charge; NAT gateways, endpoints, public IPv4 "
        "addresses and data transfer are billed separately.",
        "https://aws.amazon.com/vpc/pricing/",
        (
            "aws_security_group_rule", "aws_vpc_security_group_ingress_rule",
            "aws_vpc_security_group_egress_rule", "aws_network_acl", "aws_network_acl_rule",
            "aws_network_acl_association", "aws_route", "aws_main_route_table_association",
            "aws_default_route_table", "aws_default_security_group", "aws_default_network_acl",
            "aws_vpc_dhcp_options", "aws_vpc_dhcp_options_association", "aws_egress_only_internet_gateway",
            "aws_vpc_security_group_rules_exclusive",
        ),
    ),
    (
        "Load balancer listeners, rules and target groups have no direct charge; the load balancer "
        "hours and capacity units are billed on the load balancer.",
        "https://aws.amazon.com/elasticloadbalancing/pricing/",
        (
            "aws_lb_listener", "aws_lb_listener_rule", "aws_lb_target_group", "aws_lb_target_group_attachment",
            "aws_lb_listener_certificate", "aws_alb_listener", "aws_alb_listener_rule", "aws_alb_target_group",
            "aws_alb_target_group_attachment", "aws_alb_listener_certificate",
        ),
    ),
    (
        "RDS subnet, parameter and option groups have no direct charge; instances and storage are billed.",
        "https://aws.amazon.com/rds/pricing/",
        ("aws_db_subnet_group", "aws_db_parameter_group", "aws_db_option_group", "aws_rds_cluster_parameter_group"),
    ),
    (
        "ElastiCache parameter groups have no direct charge; cache nodes are billed.",
        "https://aws.amazon.com/elasticache/pricing/",
        ("aws_elasticache_parameter_group",),
    ),
    (
        "ElastiCache users and user-group associations have no direct charge; replication groups and nodes are billed.",
        "https://aws.amazon.com/elasticache/pricing/",
        ("aws_elasticache_user", "aws_elasticache_user_group_association"),
    ),
    (
        "Redshift subnet groups have no direct charge; cluster and serverless usage are billed.",
        "https://aws.amazon.com/redshift/pricing/",
        ("aws_redshift_subnet_group",),
    ),
    (
        "DMS endpoints and Secrets Manager secret policies have no direct charge; DMS instances, tasks and secret API usage are billed separately.",
        "https://aws.amazon.com/dms/pricing/",
        ("aws_dms_endpoint", "aws_secretsmanager_secret_policy"),
    ),
    (
        "MSK configurations have no direct charge; MSK brokers, storage and serverless usage are billed.",
        "https://aws.amazon.com/msk/pricing/",
        ("aws_msk_configuration",),
    ),
    (
        "MemoryDB users have no direct charge; MemoryDB clusters are billed separately.",
        "https://aws.amazon.com/memorydb/pricing/",
        ("aws_memorydb_user",),
    ),
    (
        "WAF web ACLs and associations have no direct charge; request, rule and managed-rule usage is billed.",
        "https://aws.amazon.com/waf/pricing/",
        ("aws_wafv2_web_acl_association",),
    ),
    (
        "Batch job queues have no direct charge; compute resources and job usage are billed separately.",
        "https://aws.amazon.com/batch/pricing/",
        ("aws_batch_job_queue",),
    ),
    (
        "Batch compute environments have no direct charge; EC2, ECS, EKS or Fargate compute resources are billed separately.",
        "https://aws.amazon.com/batch/pricing/",
        ("aws_batch_compute_environment",),
    ),
    (
        "DB proxy targets and endpoint configuration have no direct charge; DB proxy capacity and data charges are billed.",
        "https://aws.amazon.com/rds/proxy/pricing/",
        ("aws_db_proxy_target", "aws_db_proxy_default_target_group", "aws_db_proxy_endpoint"),
    ),
    (
        "Auto Scaling has no additional charge; the scaled resources and any CloudWatch alarms are billed.",
        "https://aws.amazon.com/autoscaling/pricing/",
        (
            "aws_appautoscaling_target", "aws_appautoscaling_policy", "aws_appautoscaling_scheduled_action",
            "aws_autoscaling_policy", "aws_autoscaling_schedule",
        ),
    ),
    (
        "CodeDeploy applications and deployment configurations have no charge; only on-premises "
        "instance updates are billed.",
        "https://aws.amazon.com/codedeploy/pricing/",
        ("aws_codedeploy_app", "aws_codedeploy_deployment_config"),
    ),
    (
        "KMS aliases have no charge; keys and requests are billed on the key.",
        "https://aws.amazon.com/kms/pricing/",
        ("aws_kms_alias",),
    ),
    (
        "KMS grants have no direct charge; the keys and cryptographic requests remain billable.",
        "https://aws.amazon.com/kms/pricing/",
        ("aws_kms_grant",),
    ),
    (
        "Customer gateways and VPN gateway configuration have no direct charge; VPN connections are billed separately.",
        "https://aws.amazon.com/vpn/pricing/",
        ("aws_customer_gateway", "aws_vpn_gateway", "aws_vpn_gateway_attachment", "aws_vpn_gateway_route_propagation"),
    ),
    (
        "ECS cluster capacity providers and task sets have no direct charge; compute capacity and running tasks are billed.",
        "https://aws.amazon.com/ecs/pricing/",
        ("aws_ecs_cluster_capacity_providers", "aws_ecs_task_set"),
    ),
    (
        "Placement groups have no direct charge; EC2 instances and placement charges are billed separately.",
        "https://aws.amazon.com/ec2/pricing/on-demand/",
        ("aws_placement_group",),
    ),
    (
        "CloudWatch Logs streams and delivery configuration have no direct charge; ingested, stored and delivered log data are billed.",
        "https://aws.amazon.com/cloudwatch/pricing/",
        ("aws_cloudwatch_log_stream", "aws_cloudwatch_log_delivery_source",
         "aws_cloudwatch_log_delivery_destination", "aws_cloudwatch_log_delivery"),
    ),
    (
        "API Gateway v2 routes and integrations have no direct configuration charge; API requests are billed on the API.",
        "https://aws.amazon.com/api-gateway/pricing/",
        ("aws_apigatewayv2_route", "aws_apigatewayv2_route_response",
         "aws_apigatewayv2_integration", "aws_apigatewayv2_integration_response"),
    ),
    (
        "AppSync data sources and associated GraphQL API configuration have no direct charge; API requests and real-time usage are billed.",
        "https://aws.amazon.com/appsync/pricing/",
        ("aws_appsync_datasource",),
    ),
    (
        "Secrets Manager secret rotation configuration has no direct charge; secrets and API usage are billed separately.",
        "https://aws.amazon.com/secretsmanager/pricing/",
        ("aws_secretsmanager_secret_rotation",),
    ),
    (
        "MSK SCRAM secret associations have no direct charge; MSK broker and serverless usage are billed.",
        "https://aws.amazon.com/msk/pricing/",
        ("aws_msk_scram_secret_association",),
    ),
    (
        "RAM resource associations have no direct charge; shared resources are billed to their owners.",
        "https://aws.amazon.com/ram/pricing/",
        ("aws_ram_resource_association",),
    ),
    (
        "OpenSearch Serverless security policies have no direct charge; collection compute and data usage are billed.",
        "https://aws.amazon.com/opensearch-service/pricing/",
        ("aws_opensearchserverless_security_policy",),
    ),
    (
        "Network Firewall rule and resource policies have no direct charge; firewall endpoints and data processing are billed.",
        "https://aws.amazon.com/network-firewall/pricing/",
        ("aws_networkfirewall_rule_group", "aws_networkfirewall_resource_policy"),
    ),
    (
        "EC2 key pairs and launch templates have no charge; launched instances are billed.",
        "https://aws.amazon.com/ec2/pricing/on-demand/",
        ("aws_key_pair", "aws_launch_template"),
    ),
    (
        "EC2 tags and tag associations have no charge; the tagged resources are billed separately.",
        "https://aws.amazon.com/ec2/pricing/on-demand/",
        ("aws_ec2_tag",),
    ),
    (
        "EKS access entries have no direct charge; EKS clusters and compute add-ons are billed separately.",
        "https://aws.amazon.com/eks/pricing/",
        ("aws_eks_access_entry",),
    ),
    (
        "ECR repository, registry and lifecycle policies have no charge; stored images and transfer are billed.",
        "https://aws.amazon.com/ecr/pricing/",
        ("aws_ecr_lifecycle_policy", "aws_ecr_repository_policy", "aws_ecr_registry_policy"),
    ),
    (
        "EFS mount targets, access points and file system policies have no charge; storage and "
        "throughput are billed on the file system.",
        "https://aws.amazon.com/efs/pricing/",
        ("aws_efs_mount_target", "aws_efs_access_point", "aws_efs_file_system_policy"),
    ),
    (
        "SES identities have no charge; sent and received email is billed.",
        "https://aws.amazon.com/ses/pricing/",
        ("aws_ses_domain_identity", "aws_ses_domain_dkim"),
    ),
    (
        "EKS Pod Identity and access associations have no direct charge; clusters and workloads are billed separately.",
        "https://aws.amazon.com/eks/pricing/",
        ("aws_eks_pod_identity_association", "aws_eks_access_policy_association"),
    ),
    (
        "EventBridge connections have no direct charge; event delivery and API destination calls are billed separately.",
        "https://aws.amazon.com/eventbridge/pricing/",
        ("aws_cloudwatch_event_connection",),
    ),
    (
        "Secrets Manager secret versions have no charge of their own; the secret is billed per month and API calls are billed separately.",
        "https://aws.amazon.com/secrets-manager/pricing/",
        ("aws_secretsmanager_secret_version",),
    ),
    (
        "AppConfig applications, environments, profiles and deployment strategies have no charge; configuration requests and configurations received are billed by usage.",
        "https://aws.amazon.com/systems-manager/pricing/",
        (
            "aws_appconfig_application", "aws_appconfig_environment", "aws_appconfig_configuration_profile",
            "aws_appconfig_deployment_strategy",
        ),
    ),
    (
        "ECR pull-through cache rules have no charge; the cached images are billed as ECR storage and transfer.",
        "https://aws.amazon.com/ecr/pricing/",
        ("aws_ecr_pull_through_cache_rule",),
    ),
    (
        "CloudFront origin access controls, origin access identities and response headers policies have no charge; distributions, requests and data transfer are billed.",
        "https://aws.amazon.com/cloudfront/pricing/",
        (
            "aws_cloudfront_origin_access_control", "aws_cloudfront_origin_access_identity",
            "aws_cloudfront_response_headers_policy",
        ),
    ),
    (
        "EventBridge bus permissions have no charge; events are billed on the bus.",
        "https://aws.amazon.com/eventbridge/pricing/",
        ("aws_cloudwatch_event_permission",),
    ),
    (
        "Network Firewall logging configuration and Global Accelerator listeners have no direct charge; firewall endpoints, accelerators and delivered logs are billed separately.",
        "https://aws.amazon.com/network-firewall/pricing/",
        ("aws_networkfirewall_logging_configuration", "aws_globalaccelerator_listener"),
    ),
    (
        "Scheduler schedule groups have no direct charge; schedule invocations are billed by the invoked service.",
        "https://aws.amazon.com/scheduler/pricing/",
        ("aws_scheduler_schedule_group",),
    ),
    (
        "ACM public certificates and certificate validations have no direct charge.",
        "https://aws.amazon.com/certificate-manager/pricing/",
        ("aws_acm_certificate_validation",),
    ),
    (
        # Lifecycle transitions, replication, request metrics, inventory, analytics, Intelligent-Tiering
        # monitoring and Transfer Acceleration are billed and therefore not listed.
        "S3 bucket access, encryption, versioning, website, logging and notification settings have no "
        "charge; storage, requests and data transfer are billed on the bucket (and KMS on the key).",
        "https://aws.amazon.com/s3/pricing/",
        (
            "aws_s3_bucket_public_access_block", "aws_s3_account_public_access_block", "aws_s3_bucket_versioning",
            "aws_s3_bucket_server_side_encryption_configuration", "aws_s3_bucket_ownership_controls",
            "aws_s3_bucket_policy", "aws_s3_bucket_acl", "aws_s3_bucket_cors_configuration",
            "aws_s3_bucket_website_configuration", "aws_s3_bucket_object_lock_configuration",
            "aws_s3_bucket_notification", "aws_s3_bucket_logging", "aws_s3_bucket_request_payment_configuration",
        ),
    ),
    (
        "Lambda permissions, aliases, URLs, layers and async invoke settings have no charge; requests, "
        "duration and provisioned concurrency are billed on the function.",
        "https://aws.amazon.com/lambda/pricing/",
        (
            "aws_lambda_permission", "aws_lambda_function_event_invoke_config", "aws_lambda_alias",
            "aws_lambda_layer_version", "aws_lambda_layer_version_permission", "aws_lambda_function_url",
        ),
    ),
    (
        "SQS queue and redrive policies have no charge; requests are billed on the queue.",
        "https://aws.amazon.com/sqs/pricing/",
        ("aws_sqs_queue_policy", "aws_sqs_queue_redrive_policy", "aws_sqs_queue_redrive_allow_policy"),
    ),
    (
        "SNS topic policies and subscriptions have no charge; publishes and deliveries are billed on the topic.",
        "https://aws.amazon.com/sns/pricing/",
        ("aws_sns_topic_policy", "aws_sns_topic_subscription"),
    ),
    (
        "EventBridge rules and targets have no charge; custom events and API destination calls are billed.",
        "https://aws.amazon.com/eventbridge/pricing/",
        ("aws_cloudwatch_event_rule", "aws_cloudwatch_event_target"),
    ),
    (
        "CloudWatch Logs resource policies have no charge; ingested and stored logs are billed.",
        "https://aws.amazon.com/cloudwatch/pricing/",
        ("aws_cloudwatch_log_resource_policy",),
    ),
    (
        "AWS Organizations policies, accounts, organizational units and delegations are offered at no "
        "additional charge; services used inside member accounts are billed separately.",
        "https://aws.amazon.com/organizations/pricing/",
        (
            "aws_organizations_policy", "aws_organizations_policy_attachment",
            "aws_organizations_organizational_unit", "aws_organizations_account",
            "aws_organizations_delegated_administrator", "aws_organizations_resource_policy",
        ),
    ),
    (
        "AWS IAM Identity Center permission sets, assignments and Identity Store directory objects "
        "are available at no additional charge.",
        "https://aws.amazon.com/iam/identity-center/pricing/",
        (
            "aws_ssoadmin_permission_set", "aws_ssoadmin_managed_policy_attachment",
            "aws_ssoadmin_customer_managed_policy_attachment", "aws_ssoadmin_permission_set_inline_policy",
            "aws_ssoadmin_account_assignment", "aws_ssoadmin_permissions_boundary_attachment",
            "aws_identitystore_group", "aws_identitystore_user", "aws_identitystore_group_membership",
        ),
    ),
    (
        "AWS Resource Access Manager (RAM) shares and associations have no additional charge; "
        "shared AWS resources remain billed by their respective services.",
        "https://aws.amazon.com/ram/pricing/",
        (
            "aws_ram_resource_share", "aws_ram_principal_association",
            "aws_ram_resource_share_accepter",
        ),
    ),
    (
        "AWS Backup vaults, plans, selections, lock configurations, policies and notifications have "
        "no direct charge; backup storage, cross-region copy and restores are billed by usage.",
        "https://aws.amazon.com/backup/pricing/",
        (
            "aws_backup_vault", "aws_backup_plan", "aws_backup_selection",
            "aws_backup_vault_lock_configuration", "aws_backup_vault_policy",
            "aws_backup_vault_notifications",
        ),
    ),
    (
        "AWS Cost Anomaly Detection monitors and subscriptions are free to use; SNS notifications "
        "are billed by SNS if configured.",
        "https://aws.amazon.com/aws-cost-management/aws-cost-anomaly-detection/pricing/",
        ("aws_ce_anomaly_monitor", "aws_ce_anomaly_subscription"),
    ),
    (
        "AWS Budgets monitoring budgets and Cost Categories have no direct charge; budget actions "
        "(aws_budgets_budget_action) beyond the free tier are billed separately.",
        "https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/",
        ("aws_budgets_budget", "aws_ce_cost_category"),
    ),
    (
        "AWS Backup global opt-in settings have no direct charge; backup storage and restores are billed by usage.",
        "https://aws.amazon.com/backup/pricing/",
        ("aws_backup_global_settings",),
    ),
    (
        "AWS Compute Optimizer enrollment status has no direct charge unless enhanced infrastructure metrics are enabled.",
        "https://aws.amazon.com/compute-optimizer/pricing/",
        ("aws_computeoptimizer_enrollment_status",),
    ),
    (
        "EC2 Transit Gateways have no hourly charge of their own; attachments and data processing are billed separately.",
        "https://aws.amazon.com/transit-gateway/pricing/",
        ("aws_ec2_transit_gateway",),
    ),
    (
        "Route 53 DNSSEC signing configuration has no additional Route 53 charge; the KMS key and KMS requests are billed on KMS.",
        "https://aws.amazon.com/route53/pricing/",
        ("aws_route53_key_signing_key", "aws_route53_hosted_zone_dnssec"),
    ),
    (
        "API Gateway REST configuration resources have no direct charge; API requests, data transfer and optional stage caching are billed.",
        "https://aws.amazon.com/api-gateway/pricing/",
        (
            "aws_api_gateway_account", "aws_api_gateway_deployment", "aws_api_gateway_base_path_mapping",
            "aws_api_gateway_resource", "aws_api_gateway_method", "aws_api_gateway_integration",
            "aws_api_gateway_method_response", "aws_api_gateway_integration_response",
            "aws_api_gateway_rest_api_policy", "aws_api_gateway_authorizer",
            "aws_api_gateway_gateway_response", "aws_api_gateway_model",
            "aws_api_gateway_request_validator", "aws_api_gateway_method_settings",
        ),
    ),
    (
        "AWS Glue Schema Registry is offered at no additional charge.",
        "https://aws.amazon.com/glue/pricing/",
        ("aws_glue_registry", "aws_glue_schema"),
    ),
    (
        "AWS CodeConnections (CodeStar Connections) have no direct charge; pipeline executions are billed separately.",
        "https://aws.amazon.com/codepipeline/pricing/",
        ("aws_codestarconnections_connection", "aws_codeconnections_connection"),
    ),
    (
        "Amazon Cognito app clients, domains and resource servers have no direct charge; monthly active users are billed on the user pool.",
        "https://aws.amazon.com/cognito/pricing/",
        ("aws_cognito_user_pool_client", "aws_cognito_user_pool_domain", "aws_cognito_resource_server"),
    ),
    (
        "AWS Config delivery channels, recorder status switches and aggregators have no direct charge; recorded items and rule evaluations are billed.",
        "https://aws.amazon.com/config/pricing/",
        (
            "aws_config_delivery_channel", "aws_config_configuration_recorder_status",
            "aws_config_configuration_aggregator",
        ),
    ),
    (
        "Amazon Managed Service for Prometheus alert manager and rule definitions have no direct charge; ingested samples, storage and queries are billed on the workspace.",
        "https://aws.amazon.com/prometheus/pricing/",
        ("aws_prometheus_alert_manager_definition", "aws_prometheus_rule_group_namespace"),
    ),
    (
        "Amazon Managed Grafana service account tokens have no separate charge; active users and service accounts are billed on the workspace.",
        "https://aws.amazon.com/grafana/pricing/",
        ("aws_grafana_workspace_service_account_token",),
    ),
)

FAMILY_NO_DIRECT_CHARGE_RESOURCES: dict[str, tuple[str, str]] = {
    resource_type: (description, url)
    for description, url, resource_types in _FAMILIES
    for resource_type in resource_types
}

# Free only when the configuration provably selects the free option. The predicate receives the
# statically resolved attributes and returns True only for a literal, free configuration.
CONDITIONAL_NO_DIRECT_CHARGE: dict[str, tuple[str, str, object]] = {
    "aws_acm_certificate": (
        "ACM public certificates have no charge; certificates issued from a private CA are billed.",
        "https://aws.amazon.com/certificate-manager/pricing/",
        lambda attributes: "certificate_authority_arn" not in attributes,
    ),
    "aws_ssm_parameter": (
        "Standard-tier SSM parameters have no storage charge; Advanced parameters and higher "
        "throughput API interactions are billed.",
        "https://aws.amazon.com/systems-manager/pricing/",
        # The provider default tier is Standard; any other or unresolved tier is not free.
        lambda attributes: attributes.get("tier", "Standard") == "Standard",
    ),
    "aws_vpc_endpoint": (
        "Gateway endpoints (S3 and DynamoDB) have no charge; interface and other endpoint types are billed.",
        "https://docs.aws.amazon.com/vpc/latest/privatelink/gateway-endpoints.html",
        # The provider default type is Gateway; any other or unresolved type is not free.
        lambda attributes: attributes.get("vpc_endpoint_type", "Gateway") == "Gateway",
    ),
    "aws_lambda_event_source_mapping": (
        "Lambda event source mappings in the default (on-demand) mode have no charge; provisioned "
        "pollers and enhanced metrics are billed.",
        "https://aws.amazon.com/lambda/pricing/",
        lambda attributes: not ({"provisioned_poller_config", "metrics_config"} & set(attributes)),
    ),
    "aws_codedeploy_deployment_group": (
        "CodeDeploy deployments to EC2, Lambda and ECS have no charge; on-premises instance updates are billed.",
        "https://aws.amazon.com/codedeploy/pricing/",
        lambda attributes: not ({"on_premises_instance_tag_filter", "on_premises_instance_tag_set"} & set(attributes)),
    ),
    "aws_api_gateway_stage": (
        "API Gateway REST stages without caching have no direct charge; API requests and optional cache clusters are billed.",
        "https://aws.amazon.com/api-gateway/pricing/",
        lambda attributes: attributes.get("cache_cluster_enabled", False) is False and "cache_cluster_size" not in attributes,
    ),
}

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
        "EC2 key pairs and launch templates have no charge; launched instances are billed.",
        "https://aws.amazon.com/ec2/pricing/on-demand/",
        ("aws_key_pair", "aws_launch_template"),
    ),
    (
        "ECR repository and lifecycle policies have no charge; stored images and transfer are billed.",
        "https://aws.amazon.com/ecr/pricing/",
        ("aws_ecr_lifecycle_policy", "aws_ecr_repository_policy"),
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
)

FAMILY_NO_DIRECT_CHARGE_RESOURCES: dict[str, tuple[str, str]] = {
    resource_type: (description, url)
    for description, url, resource_types in _FAMILIES
    for resource_type in resource_types
}

# Free only when the configuration provably selects the free option. The predicate receives the
# statically resolved attributes and returns True only for a literal, free configuration.
CONDITIONAL_NO_DIRECT_CHARGE: dict[str, tuple[str, str, object]] = {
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
}

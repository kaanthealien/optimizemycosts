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

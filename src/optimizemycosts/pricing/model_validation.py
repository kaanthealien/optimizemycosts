"""Evidence registry for resource cost models that may be labeled ``verified``.

A model is ``verified`` only when every gate below passes at report time:

* the registry entry exists with cited AWS documentation;
* the provider schema contains no resource attribute that the review did not classify
  (a new attribute could change the price, so it forces a new review);
* the price selected by the bundled catalog matches the independent reference in
  ``price-evidence.json`` (SKU and USD rate) for every evidenced region;
* the reviewed provider version matches the one the caller reports.

Verified means the modeled components and the unknown paths were checked. It does not mean a
complete bill: usage-based and external components stay listed as excluded and are never zero.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from importlib.resources import files
from typing import Any

from optimizemycosts.pricing.price_guards import guard_attributes

REVIEWED_PROVIDER_VERSION = "6.74.0"
CHECKED_AT = "2026-12-01"

PRICING_VPC = "https://aws.amazon.com/vpc/pricing/"
PRICING_EBS = "https://aws.amazon.com/ebs/pricing/"
DOC_EBS_VOLUME = (
    "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.74.0/"
    "website/docs/r/ebs_volume.html.markdown"
)
PRICING_ELB = "https://aws.amazon.com/elasticloadbalancing/pricing/"
PRICING_ROUTE53 = "https://aws.amazon.com/route53/pricing/"
PRICING_EC2 = "https://aws.amazon.com/ec2/pricing/on-demand/"
PRICING_RDS = "https://aws.amazon.com/rds/pricing/"
PRICING_AURORA = "https://aws.amazon.com/rds/aurora/pricing/"
DOC_RDS_CLUSTER = (
    "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.74.0/"
    "website/docs/r/rds_cluster.html.markdown"
)
DOC_RDS_CLUSTER_INSTANCE = (
    "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.74.0/"
    "website/docs/r/rds_cluster_instance.html.markdown"
)
DOC_AURORA_CREATE_CLUSTER = "https://docs.aws.amazon.com/AmazonRDS/latest/APIReference/API_CreateDBCluster.html"
PRICING_ELASTICACHE = "https://aws.amazon.com/elasticache/pricing/"
PRICING_REDSHIFT = "https://aws.amazon.com/redshift/pricing/"
PRICING_OPENSEARCH = "https://aws.amazon.com/opensearch-service/pricing/"
PRICING_KMS = "https://aws.amazon.com/kms/pricing/"
PRICING_SECRETS_MANAGER = "https://aws.amazon.com/secrets-manager/pricing/"
PRICING_CLOUDWATCH = "https://aws.amazon.com/cloudwatch/pricing/"
PRICING_WAF = "https://aws.amazon.com/waf/pricing/"
PRICING_DYNAMODB = "https://aws.amazon.com/dynamodb/pricing/provisioned/"
PRICING_MQ = "https://aws.amazon.com/amazon-mq/pricing/"
PRICING_PRIVATELINK = "https://aws.amazon.com/privatelink/pricing/"
PRICING_VPN = "https://aws.amazon.com/vpn/pricing/"
PRICING_TRANSIT_GATEWAY = "https://aws.amazon.com/transit-gateway/pricing/"
DOC_GATEWAY_ENDPOINTS = "https://docs.aws.amazon.com/vpc/latest/privatelink/gateway-endpoints.html"
_TF = "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.74.0/"
DOC_INSTANCE = _TF + "website/docs/r/instance.html.markdown"
DOC_DB_INSTANCE = _TF + "website/docs/r/db_instance.html.markdown"
DOC_ELASTICACHE_RG = _TF + "website/docs/r/elasticache_replication_group.html.markdown"
DOC_REDSHIFT = _TF + "website/docs/r/redshift_cluster.html.markdown"
DOC_REDSHIFT_SRC = _TF + "internal/service/redshift/cluster.go"
DOC_OPENSEARCH = _TF + "website/docs/r/opensearch_domain.html.markdown"
BLOG_IPV4 = "https://aws.amazon.com/blogs/aws/new-aws-public-ipv4-address-charge-public-ip-insights/"
DOC_LB = (
    "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.74.0/"
    "website/docs/r/lb.html.markdown"
)
DOC_EIP = (
    "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.74.0/"
    "website/docs/r/eip.html.markdown"
)
DOC_VPN_CONNECTION = _TF + "website/docs/r/vpn_connection.html.markdown"
DOC_TRANSIT_GATEWAY_VPC_ATTACHMENT = _TF + "website/docs/r/ec2_transit_gateway_vpc_attachment.html.markdown"


@dataclass(frozen=True)
class Component:
    name: str
    kind: str  # priced | usage | external | unmodeled-configuration
    note: str = ""


@dataclass(frozen=True)
class LinkedReview:
    """Attribute review of a resource whose configuration selects the price of the modeled resource.

    An Aurora instance is priced from its cluster's storage type, so a new cluster attribute must force
    a new review exactly like a new attribute of the instance itself."""
    resource_type: str
    priced_attributes: frozenset[str]
    guard_attributes: frozenset[str]
    neutral_attributes: frozenset[str]

    def classified(self) -> frozenset[str]:
        return self.priced_attributes | self.guard_attributes | self.neutral_attributes


@dataclass(frozen=True)
class ModelSpec:
    resource_type: str
    components: tuple[Component, ...]
    # Every provider schema attribute and block must appear in exactly one role.
    priced_attributes: frozenset[str]
    guard_attributes: frozenset[str]  # unmodeled price drivers: set, or unknown when configured -> unknown
    neutral_attributes: frozenset[str]  # reviewed: no effect on the modeled price
    evidence_components: tuple[str, ...]  # keys in price-evidence.json compared with the catalog
    documents: tuple[dict[str, str], ...]
    tests: tuple[str, ...]
    limitations: tuple[str, ...]
    # Arguments whose effect is covered by an explicit, reported assumption (for example the AMI and the OS).
    assumed_attributes: frozenset[str] = frozenset()
    linked: tuple[LinkedReview, ...] = ()

    def classified(self) -> frozenset[str]:
        return (
            self.priced_attributes | self.guard_attributes | self.neutral_attributes | self.assumed_attributes
        )

    def excluded_components(self) -> list[dict[str, str]]:
        return [
            {"name": c.name, "kind": c.kind, **({"note": c.note} if c.note else {})}
            for c in self.components if c.kind != "priced"
        ]


def _doc(source: str, claim: str, checked_at: str = CHECKED_AT) -> dict[str, str]:
    return {"source": source, "checked_at": checked_at, "claim": claim}


MODELS: dict[str, ModelSpec] = {
    "aws_nat_gateway": ModelSpec(
        resource_type="aws_nat_gateway",
        components=(
            Component("zonal_public_nat_gateway_hours", "priced", "730 hours per month"),
            Component("data_processing_per_gb", "usage", "billed per GB processed; quantity unknown"),
            Component("data_transfer", "external", "standard EC2 data transfer charges"),
            Component("public_ipv4_addresses", "external", "priced on separate aws_eip resources"),
            Component("regional_nat_gateway", "unmodeled-configuration", "billed per Availability Zone; unknown"),
            Component("private_nat_gateway", "unmodeled-configuration", "not priced; unknown"),
        ),
        priced_attributes=frozenset({"connectivity_type", "availability_mode"}),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "allocation_id", "association_id", "auto_provision_zones", "auto_scaling_ips", "id",
            "network_interface_id", "private_ip", "public_ip", "regional_nat_gateway_address",
            "regional_nat_gateway_auto_mode", "route_table_id", "secondary_allocation_ids",
            "secondary_private_ip_address_count", "secondary_private_ip_addresses", "subnet_id",
            "tags", "tags_all", "vpc_id", "availability_zone_address", "timeouts",
            # The resource region selects the price list region and is resolved by the scanner.
            "region",
        }),
        evidence_components=("nat_gateway_hours",),
        documents=(
            _doc(PRICING_VPC, "A NAT gateway is charged per NAT Gateway-hour plus per-GB data processing; "
                 "partial hours bill as full hours."),
            _doc(PRICING_VPC, "A Regional NAT Gateway is billed per Availability Zone it is configured in."),
        ),
        tests=(
            "tests/test_network_storage_models.py::test_nat_lifecycle_prices_only_the_zonal_hourly_component",
            "tests/test_network_storage_models.py::test_nat_unknown_and_unsupported_modes_are_never_priced",
            "tests/test_network_storage_models.py::test_nat_static_count_and_region",
        ),
        limitations=(
            "Only the zonal public NAT gateway hourly charge is priced; data processing is usage-based.",
        ),
    ),
    "aws_eip": ModelSpec(
        resource_type="aws_eip",
        components=(
            Component("amazon_public_ipv4_hours", "priced", "in-use and idle are the same rate"),
            Component("customer_owned_pool", "priced", "documented as not charged (COIP, Outposts only)"),
            Component("byoip_and_ipam_addresses", "unmodeled-configuration", "unknown"),
            Component("contiguous_ipv4_block", "unmodeled-configuration", "separate product; unknown"),
            Component("free_tier_allowance", "external", "account eligibility is unknown; not applied"),
        ),
        priced_attributes=frozenset({"public_ipv4_pool", "customer_owned_ipv4_pool"}),
        guard_attributes=frozenset(guard_attributes("aws_eip")),
        neutral_attributes=frozenset({
            "allocation_id", "arn", "associate_with_private_ip", "association_id", "carrier_ip",
            "customer_owned_ip", "id", "instance", "network_interface", "private_dns", "private_ip",
            "ptr_record", "public_dns", "public_ip", "tags", "tags_all", "timeouts", "region",
        }),
        evidence_components=("public_ipv4_in_use", "public_ipv4_idle"),
        documents=(
            _doc(PRICING_VPC, "In-use and idle public IPv4 addresses are charged the same hourly rate in all "
                 "AWS commercial, GovCloud and Local Zone locations."),
            _doc(PRICING_VPC, "BYOIP and customer-owned (Outposts) IPv4 addresses are not charged."),
            _doc(DOC_EIP, "address and ipam_pool_id select BYOIP or IPAM pool addresses; public_ipv4_pool "
                 "is an EC2 pool identifier or amazon."),
        ),
        tests=(
            "tests/test_network_storage_models.py::test_eip_lifecycle_uses_one_rate_for_in_use_and_idle",
            "tests/test_network_storage_models.py::test_eip_default_pool_requires_proof_it_was_not_configured",
            "tests/test_network_storage_models.py::test_eip_unmodeled_address_sources_are_unknown",
            "tests/test_network_storage_models.py::test_eip_static_estimate",
        ),
        limitations=(
            "Public IPv4 free-tier eligibility depends on the account and is not applied.",
        ),
    ),
    "aws_vpn_connection": ModelSpec(
        resource_type="aws_vpn_connection",
        components=(
            Component("standard_ipsec_connection_hours", "priced", "730 hours per month"),
            Component("high_bandwidth_and_concentrator_connections", "unmodeled-configuration", "different rates; unknown"),
            Component("transit_gateway_attachment", "external", "separately billed; not estimated here"),
            Component("data_transfer_and_acceleration", "external", "usage and Global Accelerator charges"),
            Component("tunnel_public_ipv4_addresses", "external", "charged separately"),
            Component("tunnel_logs_and_secrets", "external", "CloudWatch and Secrets Manager charges"),
        ),
        priced_attributes=frozenset({"type"}),
        guard_attributes=frozenset(guard_attributes("aws_vpn_connection")),
        neutral_attributes=frozenset({
            "arn", "core_network_arn", "core_network_attachment_arn", "customer_gateway_configuration",
            "customer_gateway_id",
            "enable_acceleration", "id", "local_ipv4_network_cidr", "local_ipv6_network_cidr",
            "outside_ip_address_type", "preshared_key_arn", "preshared_key_storage", "region",
            "remote_ipv4_network_cidr", "remote_ipv6_network_cidr", "routes", "static_routes_only",
            "tags", "tags_all", "transit_gateway_attachment_id", "transit_gateway_id",
            "transport_transit_gateway_attachment_id", "tunnel1_address", "tunnel1_bgp_asn",
            "tunnel1_bgp_holdtime", "tunnel1_cgw_inside_address", "tunnel1_dpd_timeout_action",
            "tunnel1_dpd_timeout_seconds", "tunnel1_enable_tunnel_lifecycle_control",
            "tunnel1_ike_versions", "tunnel1_inside_cidr", "tunnel1_inside_ipv6_cidr",
            "tunnel1_log_options", "tunnel1_phase1_dh_group_numbers",
            "tunnel1_phase1_encryption_algorithms", "tunnel1_phase1_integrity_algorithms",
            "tunnel1_phase1_lifetime_seconds", "tunnel1_phase2_dh_group_numbers",
            "tunnel1_phase2_encryption_algorithms", "tunnel1_phase2_integrity_algorithms",
            "tunnel1_phase2_lifetime_seconds", "tunnel1_preshared_key",
            "tunnel1_rekey_fuzz_percentage", "tunnel1_rekey_margin_time_seconds",
            "tunnel1_replay_window_size", "tunnel1_startup_action", "tunnel1_vgw_inside_address",
            "tunnel2_address", "tunnel2_bgp_asn", "tunnel2_bgp_holdtime",
            "tunnel2_cgw_inside_address", "tunnel2_dpd_timeout_action",
            "tunnel2_dpd_timeout_seconds", "tunnel2_enable_tunnel_lifecycle_control",
            "tunnel2_ike_versions", "tunnel2_inside_cidr", "tunnel2_inside_ipv6_cidr",
            "tunnel2_log_options", "tunnel2_phase1_dh_group_numbers",
            "tunnel2_phase1_encryption_algorithms", "tunnel2_phase1_integrity_algorithms",
            "tunnel2_phase1_lifetime_seconds", "tunnel2_phase2_dh_group_numbers",
            "tunnel2_phase2_encryption_algorithms", "tunnel2_phase2_integrity_algorithms",
            "tunnel2_phase2_lifetime_seconds", "tunnel2_preshared_key",
            "tunnel2_rekey_fuzz_percentage", "tunnel2_rekey_margin_time_seconds",
            "tunnel2_replay_window_size", "tunnel2_startup_action", "tunnel2_vgw_inside_address",
            "tunnel_inside_ip_version", "vgw_telemetry", "vpn_gateway_id",
        }),
        evidence_components=("vpn_connection_hours",),
        documents=(
            _doc(PRICING_VPN, "Standard Site-to-Site VPN connections are billed per connection-hour; "
                 "high-bandwidth and concentrator connections have different rates, and transfer, acceleration "
                 "and public IPv4 charges are separate.", checked_at="2026-12-03"),
            _doc(DOC_VPN_CONNECTION, "The Terraform resource requires a connection type; a configured VPN "
                 "concentrator selects a distinct pricing model.", checked_at="2026-12-03"),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_fixed_fee_unmodeled_variants_stay_unknown",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=(
            "Only type ipsec.1 is priced. Transit Gateway attachment, data transfer, acceleration, tunnel IPv4, "
            "logs, Secrets Manager storage, high-bandwidth and concentrator charges are excluded or unknown.",
        ),
    ),
    "aws_ec2_transit_gateway_vpc_attachment": ModelSpec(
        resource_type="aws_ec2_transit_gateway_vpc_attachment",
        components=(
            Component("transit_gateway_vpc_attachment_hours", "priced", "730 hours per month"),
            Component("data_processing_and_transfer", "external", "billed separately; usage is unknown"),
        ),
        priced_attributes=frozenset(),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "appliance_mode_support", "arn", "dns_support", "id", "ipv6_support", "region",
            "security_group_referencing_support", "subnet_ids", "tags", "tags_all",
            "transit_gateway_default_route_table_association", "transit_gateway_default_route_table_propagation",
            "transit_gateway_id", "vpc_id", "vpc_owner_id",
        }),
        evidence_components=("transit_gateway_vpc_attachment_hours",),
        documents=(
            _doc(PRICING_TRANSIT_GATEWAY, "Transit Gateway VPC attachments incur an hourly attachment charge; "
                 "data processing and data transfer are separate.", checked_at="2026-12-03"),
            _doc(DOC_TRANSIT_GATEWAY_VPC_ATTACHMENT, "The Terraform resource creates one Transit Gateway VPC "
                 "attachment; subnet count does not multiply the attachment-hour component.", checked_at="2026-12-03"),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=("Only the VPC attachment hourly component is priced; data processing and transfer are excluded.",),
    ),
    "aws_ebs_volume": ModelSpec(
        resource_type="aws_ebs_volume",
        components=(
            Component("gp2_gp3_provisioned_storage", "priced", "GB-month; gp3 includes the baseline"),
            Component("gp3_additional_iops_and_throughput", "unmodeled-configuration",
                      "set above 3000 IOPS or 125 MiB/s -> unknown"),
            Component("other_volume_types", "unmodeled-configuration", "io1, io2, st1, sc1, standard -> unknown"),
            Component("snapshots", "external", "separate resources and final_snapshot"),
            Component("fast_snapshot_restore", "external", "separate resource"),
            Component("volume_initialization_rate", "unmodeled-configuration", "set -> unknown"),
            Component("outposts_storage", "unmodeled-configuration", "outpost_arn set -> unknown"),
        ),
        priced_attributes=frozenset({"type", "size", "iops", "throughput"}),
        guard_attributes=frozenset(guard_attributes("aws_ebs_volume")),
        neutral_attributes=frozenset({
            "arn", "create_time", "encrypted", "final_snapshot", "id", "kms_key_id",
            "multi_attach_enabled", "snapshot_id", "tags", "tags_all", "timeouts", "region",
        }),
        evidence_components=(
            "ebs_gp2_storage", "ebs_gp3_storage", "ebs_gp3_extra_iops", "ebs_gp3_extra_throughput",
        ),
        documents=(
            _doc(PRICING_EBS, "gp2 and gp3 storage is billed by provisioned GB-month; gp2 includes I/O."),
            _doc(PRICING_EBS, "All gp3 volumes include a free baseline of 3,000 IOPS and 125 MB/s; additional "
                 "IOPS and throughput are charged separately."),
            _doc(DOC_EBS_VOLUME, "type defaults to gp2; volume_initialization_rate requires snapshot_id."),
        ),
        tests=(
            "tests/test_network_storage_models.py::test_ebs_lifecycle_prices_gp2_and_gp3_baseline_storage",
            "tests/test_network_storage_models.py::test_ebs_gp3_baseline_default_and_above_baseline_unknown",
            "tests/test_network_storage_models.py::test_ebs_unmodeled_price_drivers_are_unknown",
            "tests/test_network_storage_models.py::test_ebs_static_estimate",
        ),
        limitations=(
            "Local Zone and Wavelength Zone placement is detected only when availability_zone is a literal.",
        ),
    ),
    "aws_lb": ModelSpec(
        resource_type="aws_lb",
        components=(
            Component("application_or_network_load_balancer_hours", "priced", "730 hours per month"),
            Component("lcu_nlcu_capacity_units", "usage", "billed per capacity unit; traffic is unknown"),
            Component("public_ipv4_addresses", "usage", "billed per address; the node count varies with scale"),
            Component("data_transfer", "external", "standard EC2 data transfer, including cross-zone traffic"),
            Component("access_log_storage", "external", "log delivery storage is charged on the destination"),
            Component("gateway_load_balancer", "unmodeled-configuration", "different pricing; unknown"),
            Component("reserved_capacity", "unmodeled-configuration", "minimum_load_balancer_capacity -> unknown"),
            Component("outposts_and_ipam_addresses", "unmodeled-configuration", "customer-owned or IPAM pool -> unknown"),
        ),
        priced_attributes=frozenset({"load_balancer_type"}),
        guard_attributes=frozenset(guard_attributes("aws_lb")),
        neutral_attributes=frozenset({
            "access_logs", "arn", "arn_suffix", "client_keep_alive", "connection_logs",
            "desync_mitigation_mode", "dns_name", "dns_record_client_routing_policy",
            "drop_invalid_header_fields", "enable_cross_zone_load_balancing", "enable_deletion_protection",
            "enable_http2", "enable_prefix_for_ipv6_source_nat", "enable_tls_version_and_cipher_suite_headers",
            "enable_waf_fail_open", "enable_xff_client_port", "enable_zonal_shift",
            "enforce_security_group_inbound_rules_on_private_link_traffic", "health_check_logs", "id",
            "idle_timeout", "internal", "ip_address_type", "name", "name_prefix", "preserve_host_header",
            "region", "secondary_ips_auto_assigned_per_subnet", "security_groups", "subnet_mapping",
            "subnets", "tags", "tags_all", "timeouts", "vpc_id", "xff_header_processing_mode", "zone_id",
        }),
        evidence_components=("alb_hours", "nlb_hours"),
        documents=(
            _doc(PRICING_ELB, "An Application Load Balancer is charged per hour or partial hour plus "
                 "load balancer capacity units used per minute."),
            _doc(BLOG_IPV4, "Public IPv4 addresses are charged hourly whether or not attached to a service, "
                 "including those of load balancers."),
            _doc(DOC_LB, "load_balancer_type defaults to application; minimum_load_balancer_capacity, ipam_pools "
                 "and customer_owned_ipv4_pool change the capacity or address configuration."),
        ),
        tests=(
            "tests/test_load_balancer_model.py::test_lb_lifecycle_prices_the_hourly_component_only",
            "tests/test_load_balancer_model.py::test_lb_default_type_requires_proof_it_was_omitted",
            "tests/test_load_balancer_model.py::test_lb_unmodeled_price_drivers_are_unknown",
            "tests/test_load_balancer_model.py::test_lb_static_estimate",
        ),
        limitations=(
            "Capacity-unit usage and the public IPv4 addresses of load balancer nodes are not priced.",
        ),
    ),
    "aws_instance": ModelSpec(
        resource_type="aws_instance",
        components=(
            Component("linux_shared_on_demand_instance_hours", "priced", "730 hours per month; the OS is an assumption"),
            Component("ebs_volumes", "external", "priced on aws_ebs_volume and inline block devices"),
            Component("public_ipv4_addresses", "external", "billed per address when assigned"),
            Component("data_transfer", "external", "standard EC2 data transfer"),
            Component("detailed_monitoring", "external", "CloudWatch charges when monitoring is enabled"),
            Component("unlimited_cpu_credits", "usage", "surplus credit charges for burstable types"),
            Component("operating_system_licenses", "unmodeled-configuration", "Windows, RHEL, SUSE; assumed Linux"),
            Component("spot_dedicated_and_reserved", "unmodeled-configuration", "market options, tenancy and discounts"),
        ),
        priced_attributes=frozenset({"instance_type"}),
        assumed_attributes=frozenset({"ami"}),
        guard_attributes=frozenset(guard_attributes("aws_instance")),
        neutral_attributes=frozenset({
            "arn", "associate_public_ip_address", "disable_api_stop", "disable_api_termination", "ebs_optimized",
            "enable_primary_ipv6", "force_destroy", "hibernation", "iam_instance_profile", "id",
            "instance_initiated_shutdown_behavior", "instance_lifecycle", "instance_state", "ipv6_address_count",
            "ipv6_addresses", "key_name", "monitoring", "password_data", "placement_group", "placement_group_id",
            "placement_partition_number", "primary_network_interface_id", "private_dns", "private_ip", "public_dns",
            "public_ip", "region", "secondary_private_ips", "security_groups", "source_dest_check",
            "spot_instance_request_id", "subnet_id", "tags", "tags_all", "user_data", "user_data_base64",
            "user_data_replace_on_change", "volume_tags", "vpc_security_group_ids",
            "cpu_options", "credit_specification", "ebs_block_device", "enclave_options", "ephemeral_block_device",
            "maintenance_options", "metadata_options", "network_interface", "primary_network_interface",
            "private_dns_name_options", "root_block_device", "secondary_network_interface", "timeouts",
        }),
        evidence_components=("ec2_linux_shared",),
        documents=(
            _doc(PRICING_EC2, "On-Demand instances are billed per hour or second with no long-term commitment; "
                 "the price depends on the instance type, operating system and tenancy."),
            _doc(DOC_INSTANCE, "tenancy, instance_market_options, host_id, launch_template and "
                 "capacity_reservation_specification change how the instance is billed; get_password_data applies "
                 "to Windows AMIs."),
        ),
        tests=(
            "tests/test_compute_models.py::test_instance_lifecycle_and_operating_system_assumption",
            "tests/test_compute_models.py::test_instance_unmodeled_price_drivers_are_unknown",
            "tests/test_compute_models.py::test_instance_static_estimate",
        ),
        limitations=(
            "The operating system cannot be read from the AMI and is an explicit, reported assumption.",
            "Local and Wavelength Zones are detected only when availability_zone is a literal.",
        ),
    ),
    "aws_db_instance": ModelSpec(
        resource_type="aws_db_instance",
        components=(
            Component("mysql_postgres_mariadb_instance_hours", "priced", "Single-AZ or Multi-AZ, 730 hours per month"),
            Component("database_storage_and_iops", "external", "allocated_storage, storage_type, iops, throughput"),
            Component("backup_storage", "external", "automated backups beyond the free allocation, snapshots"),
            Component("extended_support", "usage", "per-vCPU-hour fee for engine versions past standard support"),
            Component("performance_and_database_insights", "usage", "retention beyond the free tier, advanced mode"),
            Component("enhanced_monitoring_and_log_exports", "usage", "CloudWatch charges"),
            Component("public_ipv4_addresses", "external", "billed when publicly_accessible"),
            Component("managed_master_user_secret", "external", "Secrets Manager charges"),
            Component("other_engines_and_licenses", "unmodeled-configuration", "Oracle, SQL Server, Db2, Aurora, Custom"),
            Component("rds_on_outposts", "unmodeled-configuration", "backup_target outposts -> unknown"),
        ),
        priced_attributes=frozenset({"instance_class", "engine", "multi_az"}),
        guard_attributes=frozenset(guard_attributes("aws_db_instance")),
        neutral_attributes=frozenset({
            "address", "allocated_storage", "allow_major_version_upgrade", "apply_immediately", "arn",
            "auto_minor_version_upgrade", "backup_retention_period", "backup_window", "ca_cert_identifier",
            "character_set_name", "copy_tags_to_snapshot", "custom_iam_instance_profile", "database_insights_mode",
            "db_name", "db_subnet_group_name", "dedicated_log_volume", "delete_automated_backups",
            "deletion_protection", "domain", "domain_auth_secret_arn", "domain_dns_ips", "domain_fqdn",
            "domain_iam_role_name", "domain_ou", "enabled_cloudwatch_logs_exports", "endpoint",
            "engine_lifecycle_support", "engine_version", "engine_version_actual", "final_snapshot_identifier",
            "hosted_zone_id", "iam_database_authentication_enabled", "id", "identifier", "identifier_prefix", "iops",
            "kms_key_id", "latest_restorable_time", "license_model", "listener_endpoint", "maintenance_window",
            "manage_master_user_password", "master_user_secret", "master_user_secret_kms_key_id",
            "max_allocated_storage", "monitoring_interval", "monitoring_role_arn", "multi_tenant",
            "nchar_character_set_name", "network_type", "option_group_name", "parameter_group_name", "password",
            "password_wo", "password_wo_version", "performance_insights_enabled", "performance_insights_kms_key_id",
            "performance_insights_retention_period", "port", "publicly_accessible", "region", "replica_mode",
            "replicas", "replicate_source_db", "replicate_source_db_cluster", "resource_id", "skip_final_snapshot",
            "snapshot_identifier", "status", "storage_encrypted", "storage_throughput", "storage_type", "tags",
            "tags_all", "timezone", "upgrade_rollout_order", "upgrade_storage_config", "username",
            "vpc_security_group_ids", "warning_event_categories",
            "blue_green_update", "restore_to_point_in_time", "s3_import", "timeouts",
        }),
        evidence_components=("rds_open_source",),
        documents=(
            _doc(PRICING_RDS, "On-Demand DB instances are billed per hour; Multi-AZ deployments are billed at "
                 "a separate, higher instance rate; storage, backup and I/O are billed separately."),
            _doc(DOC_DB_INSTANCE, "engine_lifecycle_support defaults to open-source-rds-extended-support; "
                 "backup_target and customer_owned_ip_enabled apply to RDS on Outposts."),
        ),
        tests=(
            "tests/test_compute_models.py::test_db_instance_lifecycle_prices_single_and_multi_az",
            "tests/test_compute_models.py::test_db_instance_unmodeled_engines_and_values_are_unknown",
            "tests/test_compute_models.py::test_db_instance_static_estimate",
        ),
        limitations=("Only MySQL, PostgreSQL and MariaDB with no license model are priced.",),
    ),
    "aws_rds_cluster_instance": ModelSpec(
        resource_type="aws_rds_cluster_instance",
        components=(
            Component("aurora_provisioned_instance_hours", "priced",
                      "730 hours per month; Standard or I/O-Optimized rate from the cluster's storage type"),
            Component("aurora_storage_and_io", "usage", "storage consumed and, on Standard, I/O requests"),
            Component("serverless_v2_capacity", "unmodeled-configuration",
                      "db.serverless instances are billed per ACU-hour; unknown"),
            Component("backup_storage_and_backtrack", "usage", "backups beyond the free allocation, Backtrack"),
            Component("extended_support", "usage", "per-vCPU-hour fee for engine versions past standard support"),
            Component("performance_and_database_insights", "usage", "retention beyond the free tier, advanced mode"),
            Component("enhanced_monitoring_and_log_exports", "usage", "CloudWatch charges"),
            Component("global_database_replicated_write_io", "usage", "billed per replicated write I/O"),
            Component("public_ipv4_addresses", "external", "billed when publicly_accessible"),
            Component("serverless_v1_limitless_and_multi_az_clusters", "unmodeled-configuration",
                      "other cluster types are unknown"),
        ),
        priced_attributes=frozenset({"instance_class", "engine", "cluster_identifier"}),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "apply_immediately", "arn", "auto_minor_version_upgrade", "availability_zone", "ca_cert_identifier",
            "copy_tags_to_snapshot", "custom_iam_instance_profile", "db_parameter_group_name",
            "db_subnet_group_name", "dbi_resource_id", "endpoint", "engine_version", "engine_version_actual",
            "force_destroy", "id", "identifier", "identifier_prefix", "kms_key_id", "monitoring_interval",
            "monitoring_role_arn", "network_type", "performance_insights_enabled",
            "performance_insights_kms_key_id", "performance_insights_retention_period", "port",
            "preferred_backup_window", "preferred_maintenance_window", "promotion_tier", "publicly_accessible",
            "region", "storage_encrypted", "tags", "tags_all", "warning_event_categories", "writer", "timeouts",
        }),
        evidence_components=("aurora_standard_instance", "aurora_io_optimized_instance"),
        linked=(
            LinkedReview(
                "aws_rds_cluster",
                priced_attributes=frozenset({"engine", "storage_type"}),
                guard_attributes=frozenset(guard_attributes("aws_rds_cluster")),
                neutral_attributes=frozenset({
                    "allocated_storage", "allow_major_version_upgrade", "apply_immediately", "arn",
                    "auto_minor_version_upgrade", "availability_zones", "backtrack_window",
                    "backup_retention_period", "ca_certificate_identifier", "ca_certificate_valid_till",
                    "cluster_identifier", "cluster_identifier_prefix", "cluster_members", "cluster_resource_id",
                    "copy_tags_to_snapshot", "database_insights_mode", "database_name",
                    "db_cluster_parameter_group_name", "db_instance_parameter_group_name", "db_subnet_group_name",
                    "db_system_id", "delete_automated_backups", "deletion_protection", "domain",
                    "domain_iam_role_name", "enable_global_write_forwarding", "enable_http_endpoint",
                    "enable_local_write_forwarding", "enabled_cloudwatch_logs_exports", "endpoint",
                    "engine_lifecycle_support", "engine_version", "engine_version_actual",
                    "final_snapshot_identifier", "global_cluster_identifier", "hosted_zone_id",
                    "iam_database_authentication_enabled", "iam_roles", "id", "iops", "kms_key_id",
                    "manage_master_user_password", "master_password", "master_password_wo",
                    "master_password_wo_version", "master_user_secret", "master_user_secret_kms_key_id",
                    "master_username", "monitoring_interval", "monitoring_role_arn", "network_type",
                    "performance_insights_enabled", "performance_insights_kms_key_id",
                    "performance_insights_retention_period", "port", "preferred_backup_window",
                    "preferred_maintenance_window", "publicly_accessible", "reader_endpoint", "region",
                    "replication_source_identifier", "skip_final_snapshot", "snapshot_identifier",
                    "source_region", "storage_encrypted", "tags", "tags_all", "upgrade_rollout_order",
                    "vpc_security_group_ids", "warning_event_categories",
                    "restore_to_point_in_time", "s3_import", "serverlessv2_scaling_configuration", "timeouts",
                }),
            ),
        ),
        documents=(
            _doc(PRICING_AURORA, "Aurora provisioned instances are billed per DB instance-hour; instance charges "
                 "apply to primary instances and replicas; Standard and I/O-Optimized have different instance, "
                 "storage and I/O charges."),
            _doc(DOC_AURORA_CREATE_CLUSTER, "Aurora DB cluster storage types are aurora and aurora-iopt1; the "
                 "default is aurora."),
            _doc(DOC_RDS_CLUSTER, "storage_type is empty (Standard) or aurora-iopt1 for Aurora DB clusters; "
                 "engine_mode defaults to provisioned; cluster_scalability_type limitless is Aurora Limitless."),
            _doc(DOC_RDS_CLUSTER_INSTANCE, "cluster_identifier names the aws_rds_cluster the instance belongs to; "
                 "engine must match the cluster; instance_class db.serverless selects Serverless v2 capacity."),
        ),
        tests=(
            "tests/test_aurora_model.py::test_aurora_static_prices_instances_by_cluster_storage_tier",
            "tests/test_aurora_model.py::test_aurora_static_unmodeled_and_unlinked_instances_stay_unknown",
            "tests/test_aurora_model.py::test_aurora_plan_prices_instances_by_cluster_storage_tier",
            "tests/test_aurora_model.py::test_aurora_plan_unlinked_unknown_and_unmodeled_stay_unknown",
        ),
        limitations=(
            "Only provisioned Aurora MySQL and Aurora PostgreSQL instances in a cluster of the same plan or "
            "module are priced; storage, I/O, backups and Serverless v2 capacity are usage-based.",
        ),
    ),
    "aws_elasticache_replication_group": ModelSpec(
        resource_type="aws_elasticache_replication_group",
        components=(
            Component("redis_valkey_node_hours", "priced", "nodes x 730 hours per month"),
            Component("backup_storage", "external", "snapshots beyond the free allocation"),
            Component("data_transfer", "external", "cross-AZ and cross-region transfer"),
            Component("global_datastore_replication", "external", "cross-region replication traffic"),
            Component("extended_support", "usage", "per-node-hour fee for engine versions past standard support"),
            Component("sync_durability_and_outposts", "unmodeled-configuration", "separate products -> unknown"),
            Component("per_shard_replica_counts", "unmodeled-configuration", "node_group_configuration -> unknown"),
        ),
        priced_attributes=frozenset({
            "node_type", "engine", "num_cache_clusters", "num_node_groups", "replicas_per_node_group", "cluster_mode",
        }),
        guard_attributes=frozenset(guard_attributes("aws_elasticache_replication_group")),
        neutral_attributes=frozenset({
            "apply_immediately", "arn", "at_rest_encryption_enabled", "auth_token", "auth_token_update_strategy",
            "auth_token_wo", "auth_token_wo_version", "auto_minor_version_upgrade", "automatic_failover_enabled",
            "cluster_enabled", "configuration_endpoint_address", "description", "engine_version",
            "engine_version_actual", "final_snapshot_identifier", "id", "ip_discovery", "kms_key_id",
            "maintenance_window", "member_clusters", "multi_az_enabled", "network_type", "notification_topic_arn",
            "parameter_group_name", "port", "preferred_cache_cluster_azs", "primary_endpoint_address",
            "reader_endpoint_address", "region", "replication_group_id", "security_group_ids",
            "security_group_names", "snapshot_arns", "snapshot_name", "snapshot_retention_limit", "snapshot_window",
            "subnet_group_name", "tags", "tags_all", "transit_encryption_enabled", "transit_encryption_mode",
            "user_group_ids", "log_delivery_configuration", "timeouts",
        }),
        evidence_components=("elasticache_node",),
        documents=(
            _doc(PRICING_ELASTICACHE, "On-Demand nodes are billed per hour at a rate that depends on the node "
                 "type and engine; backup storage and data transfer are billed separately."),
            _doc(DOC_ELASTICACHE_RG, "Cluster mode counts num_node_groups x (replicas_per_node_group + 1); "
                 "num_cache_clusters defaults to 1 and conflicts with num_node_groups; engine defaults to redis."),
        ),
        tests=(
            "tests/test_compute_models.py::test_elasticache_lifecycle_counts_nodes_and_applies_documented_defaults",
            "tests/test_compute_models.py::test_elasticache_inconsistent_or_unmodeled_configuration_is_unknown",
            "tests/test_compute_models.py::test_elasticache_static_estimate",
        ),
        limitations=("Engine versions past standard support add an extended-support fee that is not priced.",),
    ),
    "aws_redshift_cluster": ModelSpec(
        resource_type="aws_redshift_cluster",
        components=(
            Component("provisioned_compute_node_hours", "priced", "nodes x 730 hours per month"),
            Component("managed_storage", "usage", "ra3 managed storage is billed per GB-month"),
            Component("snapshots_and_backups", "external", "storage beyond the free allocation"),
            Component("concurrency_scaling", "usage", "billed per second beyond the free credits"),
            Component("spectrum_and_data_transfer", "usage", "billed per terabyte scanned and transferred"),
            Component("public_ipv4_addresses", "external", "billed when publicly_accessible"),
            Component("multi_az_clusters", "unmodeled-configuration", "multi_az -> unknown"),
            Component("restored_clusters", "unmodeled-configuration", "snapshot restore -> unknown"),
        ),
        priced_attributes=frozenset({"node_type", "number_of_nodes", "cluster_type", "multi_az"}),
        guard_attributes=frozenset(guard_attributes("aws_redshift_cluster")),
        neutral_attributes=frozenset({
            "allow_version_upgrade", "apply_immediately", "aqua_configuration_status", "arn",
            "automated_snapshot_retention_period", "availability_zone", "availability_zone_relocation_enabled",
            "cluster_identifier", "cluster_namespace_arn", "cluster_nodes", "cluster_parameter_group_name",
            "cluster_public_key", "cluster_revision_number", "cluster_subnet_group_name", "cluster_version",
            "database_name", "default_iam_role_arn", "dns_name", "elastic_ip", "encrypted", "endpoint",
            "enhanced_vpc_routing", "final_snapshot_identifier", "iam_roles", "id", "kms_key_id",
            "maintenance_track_name", "manage_master_password", "manual_snapshot_retention_period",
            "master_password", "master_password_secret_arn", "master_password_secret_kms_key_id",
            "master_password_wo", "master_password_wo_version", "master_username", "owner_account", "port",
            "preferred_maintenance_window", "publicly_accessible", "region", "skip_final_snapshot", "tags",
            "tags_all", "vpc_security_group_ids", "timeouts",
        }),
        evidence_components=("redshift_node",),
        documents=(
            _doc(PRICING_REDSHIFT, "On-Demand provisioned clusters are billed per node-hour; managed storage, "
                 "concurrency scaling and snapshots are billed separately."),
            _doc(DOC_REDSHIFT, "number_of_nodes defaults to 1 and multi_az is optional."),
            _doc(DOC_REDSHIFT_SRC, "The provider sends multi-node only when number_of_nodes is above 1 and "
                 "single-node otherwise, so the node count alone decides the compute price."),
        ),
        tests=(
            "tests/test_compute_models.py::test_redshift_lifecycle_uses_the_node_count_not_cluster_type",
            "tests/test_compute_models.py::test_redshift_unmodeled_configuration_is_unknown",
            "tests/test_compute_models.py::test_redshift_static_estimate",
        ),
        limitations=("Only single-AZ provisioned clusters are priced.",),
    ),
    "aws_opensearch_domain": ModelSpec(
        resource_type="aws_opensearch_domain",
        components=(
            Component("data_node_hours", "priced", "instance_count x 730 hours per month"),
            Component("dedicated_master_node_hours", "priced", "dedicated_master_count x 730 hours per month"),
            Component("ebs_storage_and_iops", "external", "billed per GB-month on ebs_options"),
            Component("ultrawarm_and_cold_storage", "unmodeled-configuration", "warm_enabled -> unknown"),
            Component("coordinator_nodes", "unmodeled-configuration", "node_options -> unknown"),
            Component("extended_support", "usage", "per-instance-hour fee for versions past standard support"),
            Component("snapshots_and_data_transfer", "external", "S3 and transfer charges"),
        ),
        priced_attributes=frozenset({"cluster_config"}),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "access_policies", "advanced_options", "arn", "dashboard_endpoint", "dashboard_endpoint_v2",
            "domain_endpoint_v2_hosted_zone_id", "domain_id", "domain_name", "endpoint", "endpoint_v2",
            "engine_version", "id", "ip_address_type", "region", "tags", "tags_all",
            "advanced_security_options", "aiml_options", "auto_tune_options", "cognito_options",
            "deployment_strategy_options", "domain_endpoint_options", "ebs_options", "encrypt_at_rest",
            "identity_center_options", "log_publishing_options", "node_to_node_encryption",
            "off_peak_window_options", "snapshot_options", "software_update_options", "timeouts", "vpc_options",
        }),
        evidence_components=("opensearch_data_node",),
        documents=(
            _doc(PRICING_OPENSEARCH, "Provisioned domains are billed per instance-hour for data, dedicated "
                 "main and warm nodes; storage and transfer are billed separately."),
            _doc(DOC_OPENSEARCH, "cluster_config holds instance_type, instance_count, dedicated_master_* "
                 "and warm_* arguments; warm_type and warm_count apply only when warm_enabled is true."),
        ),
        tests=(
            "tests/test_compute_models.py::test_opensearch_lifecycle_prices_data_and_dedicated_master_nodes",
            "tests/test_compute_models.py::test_opensearch_unmodeled_node_roles_are_unknown",
            "tests/test_compute_models.py::test_opensearch_static_estimate",
        ),
        limitations=("UltraWarm, cold storage and coordinator nodes make the price unknown.",),
    ),
    "aws_kms_key": ModelSpec(
        resource_type="aws_kms_key",
        components=(
            Component("customer_managed_key_month", "priced", "one key version, prorated hourly"),
            Component("rotated_key_versions", "unmodeled-configuration",
                      "the first and second rotation each add one key-month later; not in the first month"),
            Component("api_requests", "usage", "billed per request after the free tier; quantity unknown"),
            Component("cloudhsm_or_external_key_store", "external", "CloudHSM clusters are billed separately"),
        ),
        priced_attributes=frozenset(),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            # Symmetric, asymmetric, HMAC, multi-Region, imported, CloudHSM and XKS keys cost the same.
            "customer_master_key_spec", "key_usage", "multi_region", "custom_key_store_id", "xks_key_id",
            "enable_key_rotation", "rotation_period_in_days", "is_enabled", "deletion_window_in_days",
            "bypass_policy_lockout_safety_check", "description", "policy", "tags", "tags_all",
            "arn", "id", "key_id", "timeouts", "region",
        }),
        evidence_components=("kms_key_month",),
        documents=(
            _doc(PRICING_KMS, "Each KMS key costs $1/month (prorated hourly); the price is the same for symmetric, "
                 "asymmetric, HMAC, multi-Region, imported, CloudHSM and external key store keys."),
            _doc(PRICING_KMS, "The first and second rotation of a key each add $1/month; later rotations are not billed."),
            _doc(PRICING_KMS, "Keys scheduled for deletion are not charged."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_match_independent_evidence",
        ),
        limitations=("Rotation adds up to two key-months in later months; requests are usage-based.",),
    ),
    "aws_secretsmanager_secret": ModelSpec(
        resource_type="aws_secretsmanager_secret",
        components=(
            Component("secret_month", "priced", "one secret, prorated hourly"),
            Component("api_calls", "usage", "billed per 10,000 calls; quantity unknown"),
            Component("replica_secrets", "unmodeled-configuration", "replicas make the price unknown"),
            Component("free_trial", "external", "the 30-day trial for new secrets is not applied"),
        ),
        priced_attributes=frozenset(),
        guard_attributes=frozenset({"replica", "type"}),
        neutral_attributes=frozenset({
            "description", "force_overwrite_replica_secret", "kms_key_id", "name", "name_prefix", "policy",
            "recovery_window_in_days", "tags", "tags_all", "arn", "id", "region",
        }),
        evidence_components=("secretsmanager_secret_month",),
        documents=(
            _doc(PRICING_SECRETS_MANAGER, "Secrets Manager charges per secret per month, prorated for secrets "
                 "stored less than a month, plus a charge per 10,000 API calls."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_fixed_fee_unmodeled_variants_stay_unknown",
        ),
        limitations=("Replica secrets and managed external secrets make the price unknown.",),
    ),
    "aws_cloudwatch_metric_alarm": ModelSpec(
        resource_type="aws_cloudwatch_metric_alarm",
        components=(
            Component("single_metric_alarm_month", "priced", "standard or high resolution from the period"),
            Component("metric_math_and_query_alarms", "unmodeled-configuration", "billed per metric; unknown"),
            Component("anomaly_detection_alarms", "unmodeled-configuration", "two band metrics extra; unknown"),
            Component("free_tier_alarms", "external", "the account-wide free tier is not applied"),
        ),
        priced_attributes=frozenset({"period", "metric_name"}),
        guard_attributes=frozenset({
            "metric_query", "threshold_metric_id", "evaluation_criteria", "evaluation_interval",
            "warm_up_configuration",
        }),
        neutral_attributes=frozenset({
            "actions_enabled", "alarm_actions", "alarm_description", "alarm_name", "comparison_operator",
            "datapoints_to_alarm", "dimensions", "evaluate_low_sample_count_percentiles", "evaluation_periods",
            "evaluation_window", "extended_statistic", "insufficient_data_actions", "namespace", "ok_actions",
            "statistic", "tags", "tags_all", "threshold", "treat_missing_data", "unit", "arn", "id", "region",
        }),
        evidence_components=("cloudwatch_alarm_standard_month", "cloudwatch_alarm_high_resolution_month"),
        documents=(
            _doc(PRICING_CLOUDWATCH, "Metric alarms incur costs for each metric listed in the alarm metric "
                 "expression; alarm costs are prorated by the hour."),
            _doc(PRICING_CLOUDWATCH, "High-resolution alarms have an evaluation period of less than 60 seconds."),
            _doc(PRICING_CLOUDWATCH, "Anomaly detection alarms add two alarm-metric costs for the band metrics."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_fixed_fee_unmodeled_variants_stay_unknown",
        ),
        limitations=("Metric math, anomaly detection, PromQL and Metrics Insights alarms are unknown.",),
    ),
    "aws_cloudwatch_composite_alarm": ModelSpec(
        resource_type="aws_cloudwatch_composite_alarm",
        components=(
            Component("composite_alarm_month", "priced", "one composite alarm per month"),
            Component("child_alarms_and_notifications", "external", "referenced alarms and SNS notifications are billed separately"),
        ),
        priced_attributes=frozenset(),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "actions_enabled", "actions_suppressor", "alarm_actions", "alarm_description", "alarm_name",
            "alarm_rule", "insufficient_data_actions", "ok_actions", "tags", "tags_all", "arn", "id", "region",
        }),
        evidence_components=("cloudwatch_alarm_composite_month",),
        documents=(
            _doc(PRICING_CLOUDWATCH, "Composite alarms are billed per composite alarm per month, prorated by the hour."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=("Referenced child alarms and notification delivery are billed on their own resources.",),
    ),
    "aws_cloudwatch_dashboard": ModelSpec(
        resource_type="aws_cloudwatch_dashboard",
        components=(
            Component("dashboard_month", "priced", "one CloudWatch dashboard per month"),
            Component("dashboard_api_requests", "usage", "GetDashboard/PutDashboard/ListDashboards API calls beyond free tier"),
            Component("free_tier", "external", "account-wide 3-dashboard free tier is not applied"),
        ),
        priced_attributes=frozenset(),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "dashboard_body", "dashboard_name", "region", "dashboard_arn", "id", "account_id",
        }),
        evidence_components=("cloudwatch_dashboard_month",),
        documents=(
            _doc(PRICING_CLOUDWATCH, "CloudWatch dashboards are billed per dashboard per month ($3.00/dashboard/month); the account-wide free tier is not applied."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=("Account-wide 3-dashboard free tier and dashboard API request charges are excluded.",),
    ),
    "aws_route53_zone": ModelSpec(
        resource_type="aws_route53_zone",
        components=(
            Component("hosted_zone_month", "priced", "base monthly rate for the first 25 hosted zones"),
            Component("volume_discount_above_25_zones", "external", "account-wide discount above 25 hosted zones is not applied"),
            Component("dns_queries_and_extra_records", "usage", "DNS queries and records beyond 10,000 per zone are usage-based"),
        ),
        priced_attributes=frozenset(),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "comment", "delegation_set_id", "enable_accelerated_recovery", "force_destroy", "name",
            "tags", "tags_all", "vpc", "arn", "id", "name_servers", "primary_name_server", "zone_id",
        }),
        evidence_components=("route53_hosted_zone_month",),
        documents=(
            _doc(PRICING_ROUTE53, "Hosted zones are billed per hosted zone per month ($0.50 for the first 25 hosted zones; $0.10 for additional zones)."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=("Account-wide volume discount above 25 hosted zones and DNS query charges are excluded.",),
    ),
    "aws_route53_health_check": ModelSpec(
        resource_type="aws_route53_health_check",
        components=(
            Component("aws_endpoint_health_check_month", "priced", "base monthly rate for CALCULATED or CLOUDWATCH_METRIC health checks"),
            Component("free_tier_first_50_aws_checks", "external", "account-wide free tier for the first 50 AWS endpoint health checks is not applied"),
            Component("endpoint_and_optional_feature_health_checks", "unmodeled-configuration", "HTTP/HTTPS/TCP/string-match/recovery-control health checks depend on AWS vs non-AWS target and optional features"),
        ),
        priced_attributes=frozenset({"type"}),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "arn", "child_health_threshold", "child_healthchecks", "cloudwatch_alarm_name",
            "cloudwatch_alarm_region", "disabled", "enable_sni", "failure_threshold", "fqdn",
            "id", "insufficient_data_health_status", "invert_healthcheck", "ip_address",
            "measure_latency", "port", "reference_name", "regions", "request_interval",
            "resource_path", "routing_control_arn", "search_string", "tags", "tags_all", "triggers",
        }),
        evidence_components=("route53_health_check_aws_month",),
        documents=(
            _doc(PRICING_ROUTE53, "Calculated and CloudWatch alarm health checks are billed at the AWS endpoint basic rate ($0.50/month after the first 50 account-wide AWS health checks)."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=(
            "Only CALCULATED and CLOUDWATCH_METRIC health checks are priced; endpoint health checks stay unknown because configuration does not state whether the target is an AWS or non-AWS endpoint.",
        ),
    ),
    "aws_route53profiles_profile": ModelSpec(
        resource_type="aws_route53profiles_profile",
        components=(
            Component("profile_base_package_hours", "priced", "730 hours per month for the Route 53 Profile base package (includes up to 100 VPC associations)"),
            Component("extra_vpc_associations", "usage", "VPC associations beyond 100 per profile are billed separately per VPC-hour"),
        ),
        priced_attributes=frozenset(),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "arn", "id", "name", "region", "share_status", "status", "status_message",
            "tags", "tags_all", "timeouts",
        }),
        evidence_components=("route53_profile_hours",),
        documents=(
            _doc(PRICING_ROUTE53, "Route 53 Profiles are billed $0.75 per profile per hour (includes up to 100 VPC associations)."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=("Profile base package hours only (includes up to 100 VPC associations); additional VPC associations are billed separately.",),
    ),
    "aws_wafv2_web_acl": ModelSpec(
        resource_type="aws_wafv2_web_acl",
        components=(
            Component("web_acl_month", "priced", "base monthly charge per WAFv2 Web ACL (REGIONAL or CLOUDFRONT)"),
            Component("rules_and_managed_rule_groups", "unmodeled-configuration", "per-rule ($1/month) and paid managed rule group fees (Bot Control, ATP, ACFP) are excluded"),
            Component("web_requests_and_captcha", "usage", "web requests processed, CAPTCHA and challenge fees are usage-based"),
            Component("shield_advanced", "external", "AWS Shield Advanced fee waivers are account-level and not applied"),
        ),
        priced_attributes=frozenset({"scope"}),
        guard_attributes=frozenset(),
        neutral_attributes=frozenset({
            "application_integration_url", "arn", "association_config", "capacity", "captcha_config",
            "challenge_config", "custom_response_body", "data_protection_config", "default_action",
            "description", "id", "lock_token", "name", "name_prefix", "region", "rule", "rule_json",
            "tags", "tags_all", "token_domains", "visibility_config",
        }),
        evidence_components=("wafv2_web_acl_month", "wafv2_web_acl_global_month"),
        documents=(
            _doc(PRICING_WAF, "AWS WAFv2 Web ACLs are billed $5.00 per Web ACL per month (prorated hourly) for REGIONAL and CLOUDFRONT scopes."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=("Base Web ACL monthly charge only; rules, managed rule groups, requests, CAPTCHA/challenge and Shield Advanced waivers are excluded.",),
    ),
    "aws_dynamodb_table": ModelSpec(
        resource_type="aws_dynamodb_table",
        components=(
            Component("provisioned_rcu_hours", "priced", "730 hours per provisioned read capacity unit (STANDARD table class)"),
            Component("provisioned_wcu_hours", "priced", "730 hours per provisioned write capacity unit (STANDARD table class)"),
            Component("free_tier_25_rcu_wcu", "external", "account-wide 25 RCU / 25 WCU free tier is not applied"),
            Component("storage_backups_streams_and_transfer", "usage", "table storage, PITR/on-demand backups, streams and data transfer are usage-based"),
            Component("pay_per_request_ia_gsi_and_replicas", "unmodeled-configuration", "PAY_PER_REQUEST tables use usage scenarios; IA class, GSIs and global table replicas are unknown"),
        ),
        priced_attributes=frozenset({"billing_mode", "table_class", "read_capacity", "write_capacity"}),
        guard_attributes=frozenset({"replica", "global_secondary_index"}),
        neutral_attributes=frozenset({
            "account_id", "arn", "attribute", "deletion_protection_enabled", "global_table_witness",
            "hash_key", "id", "import_table", "local_secondary_index", "name", "on_demand_throughput",
            "point_in_time_recovery", "range_key", "region", "restore_backup_arn", "restore_date_time",
            "restore_source_name", "restore_source_table_arn", "restore_to_latest_time",
            "server_side_encryption", "stream_arn", "stream_enabled", "stream_label", "stream_view_type",
            "tags", "tags_all", "timeouts", "ttl", "warm_throughput",
        }),
        evidence_components=("dynamodb_provisioned_rcu_hours", "dynamodb_provisioned_wcu_hours"),
        documents=(
            _doc(PRICING_DYNAMODB, "DynamoDB STANDARD tables in PROVISIONED mode are billed per provisioned RCU-hour and WCU-hour; the 25 RCU / 25 WCU account-wide free tier is not applied."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=(
            "Provisioned STANDARD RCU/WCU hours only (without GSIs or global replicas); storage, backups, streams, free tier and PAY_PER_REQUEST usage are excluded.",
        ),
    ),
    "aws_elasticache_cluster": ModelSpec(
        resource_type="aws_elasticache_cluster",
        components=(
            Component("cache_node_hours", "priced", "730 hours per node for standalone Redis, Memcached or Valkey clusters"),
            Component("backups_and_transfer", "usage", "snapshot storage and data transfer are usage-based"),
            Component("replication_group_and_outposts", "unmodeled-configuration", "replication group member clusters, Outposts and Local Zones stay unknown"),
        ),
        priced_attributes=frozenset({"node_type", "engine", "num_cache_nodes"}),
        guard_attributes=frozenset({"replication_group_id", "preferred_outpost_arn", "outpost_mode", "availability_zone"}),
        neutral_attributes=frozenset({
            "apply_immediately", "arn", "auto_minor_version_upgrade", "az_mode", "cache_nodes",
            "cluster_address", "cluster_id", "configuration_endpoint", "engine_version",
            "engine_version_actual", "final_snapshot_identifier", "id", "ip_discovery",
            "log_delivery_configuration", "maintenance_window", "network_type", "notification_topic_arn",
            "parameter_group_name", "port", "preferred_availability_zones", "region",
            "security_group_ids", "snapshot_arns", "snapshot_name", "snapshot_retention_limit",
            "snapshot_window", "subnet_group_name", "tags", "tags_all", "transit_encryption_enabled",
        }),
        evidence_components=("elasticache_node",),
        documents=(
            _doc(PRICING_ELASTICACHE, "Standalone ElastiCache clusters are billed per cache node-hour for Redis, Memcached and Valkey."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=("Standalone On-Demand node-hours only; clusters attached to a replication group, backups and data transfer are excluded.",),
    ),
    "aws_mq_broker": ModelSpec(
        resource_type="aws_mq_broker",
        components=(
            Component("broker_instance_hours", "priced", "730 hours per month for ActiveMQ/RabbitMQ Single-AZ or Multi-AZ brokers"),
            Component("storage_and_transfer", "usage", "EFS/EBS broker storage and data transfer are usage-based"),
            Component("crdr_replication", "unmodeled-configuration", "Cross-region data replication (CRDR) uses a separate rate"),
        ),
        priced_attributes=frozenset({"host_instance_type", "engine_type", "deployment_mode"}),
        guard_attributes=frozenset({"data_replication_mode"}),
        neutral_attributes=frozenset({
            "apply_immediately", "arn", "authentication_strategy", "auto_minor_version_upgrade",
            "broker_name", "configuration", "data_replication_primary_broker_arn", "encryption_options",
            "engine_version", "id", "instances", "ldap_server_metadata", "logs",
            "maintenance_window_start_time", "pending_data_replication_mode", "publicly_accessible",
            "region", "security_groups", "storage_type", "subnet_ids", "tags", "tags_all",
            "timeouts", "user",
        }),
        evidence_components=("mq_broker",),
        documents=(
            _doc(PRICING_MQ, "Amazon MQ brokers are billed per broker instance-hour by engine (ActiveMQ/RabbitMQ), instance type and deployment mode."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_plan_prices_fixed_fee_resources_through_their_lifecycle",
        ),
        limitations=("Broker instance hours only; EFS/EBS storage, data transfer and CRDR replication are excluded.",),
    ),
    "aws_autoscaling_group": ModelSpec(
        resource_type="aws_autoscaling_group",
        components=(
            Component("on_demand_compute_hours", "priced", "730 hours per instance for resolved launch_template instance_type and desired_capacity/min_size (Linux shared-tenancy On-Demand)"),
            Component("dynamic_scaling_storage_and_transfer", "usage", "auto-scaling fluctuations, EBS volumes and data transfer are excluded"),
            Component("mixed_policies_and_spot", "unmodeled-configuration", "mixed_instances_policy, launch_configuration and Spot launch templates stay unknown"),
        ),
        priced_attributes=frozenset({"launch_template", "desired_capacity", "min_size"}),
        guard_attributes=frozenset({"mixed_instances_policy", "launch_configuration"}),
        neutral_attributes=frozenset({
            "account_id", "arn", "availability_zone_distribution", "availability_zones",
            "capacity_rebalance", "capacity_reservation_specification", "context", "default_cooldown",
            "default_instance_warmup", "desired_capacity_type", "enabled_metrics", "force_delete",
            "force_delete_warm_pool", "health_check_grace_period", "health_check_type", "id",
            "ignore_failed_scaling_activities", "initial_lifecycle_hook", "instance_maintenance_policy",
            "instance_refresh", "load_balancers", "max_instance_lifetime", "max_size", "metrics_granularity",
            "min_elb_capacity", "name", "name_prefix", "placement_group", "predicted_capacity",
            "protect_from_scale_in", "region", "service_linked_role_arn", "suspended_processes",
            "tag", "target_group_arns", "termination_policies", "timeouts", "traffic_source",
            "vpc_zone_identifier", "wait_for_capacity_timeout", "wait_for_elb_capacity", "warm_pool",
            "warm_pool_size",
        }),
        assumed_attributes=frozenset({"ami"}),
        evidence_components=("ec2_linux_shared",),
        documents=(
            _doc(PRICING_EC2, "EC2 Auto Scaling has no additional charge; EC2 instances launched by the group are billed at standard On-Demand EC2 rates."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
        ),
        limitations=(
            "Linux shared-tenancy On-Demand compute for fixed desired_capacity (or min_size when omitted) from a same-module launch_template; dynamic scaling, Spot, storage and transfer are excluded.",
        ),
    ),
    "aws_vpc_endpoint": ModelSpec(
        resource_type="aws_vpc_endpoint",
        components=(
            Component("interface_endpoint_az_hours", "priced", "730 hours per subnet (Availability Zone)"),
            Component("gateway_endpoint", "priced", "documented as no additional charge (S3 and DynamoDB)"),
            Component("data_processing_per_gb", "usage", "billed per GB processed; quantity unknown"),
            Component("cross_region_data_transfer", "external", "inter-Region transfer is billed separately"),
            Component("resource_service_network_and_gwlb_endpoints", "unmodeled-configuration", "unknown"),
        ),
        priced_attributes=frozenset({"vpc_endpoint_type", "subnet_ids"}),
        guard_attributes=frozenset({"resource_configuration_arn", "service_network_arn"}),
        neutral_attributes=frozenset({
            # subnet_configuration selects addresses inside the subnets listed in subnet_ids.
            "subnet_configuration", "auto_accept", "dns_options", "ip_address_type", "policy",
            "private_dns_enabled", "route_table_ids", "security_group_ids", "service_name",
            # Cross-Region interface endpoints have no hourly premium.
            "service_region", "tags", "tags_all", "vpc_id", "timeouts", "arn", "cidr_blocks", "dns_entry", "id",
            "network_interface_ids", "owner_id", "prefix_list_id", "requester_managed", "state", "region",
        }),
        evidence_components=("vpc_interface_endpoint_hours",),
        documents=(
            _doc(PRICING_PRIVATELINK, "Each VPC endpoint is billed for each hour it remains provisioned in each "
                 "Availability Zone; partial hours bill as full hours; data processing is billed per GB."),
            _doc(PRICING_PRIVATELINK, "Cross-Region interface endpoints have no premium on hours or processing."),
            _doc(DOC_GATEWAY_ENDPOINTS, "There is no additional charge for using gateway endpoints."),
        ),
        tests=(
            "tests/test_fixed_fee_models.py::test_fixed_fee_models_price_one_unit_per_resource",
            "tests/test_fixed_fee_models.py::test_vpc_endpoint_gateway_is_free_and_interface_bills_per_subnet",
        ),
        limitations=(
            "Some AWS services include their interface endpoint cost in the service price; the endpoint is "
            "still shown at the PrivateLink rate.",
        ),
    ),
}

EXCLUDED_COMPONENTS: dict[str, list[dict[str, str]]] = {
    name: spec.excluded_components() for name, spec in MODELS.items()
}


_EVIDENCE_SCHEMA = 2


def load_price_evidence() -> dict[str, Any]:
    text = files("optimizemycosts").joinpath("data", "price-evidence.json").read_text(encoding="utf-8")
    document = json.loads(text)
    if not isinstance(document, dict) or document.get("schema_version") != _EVIDENCE_SCHEMA:
        raise ValueError("Unsupported price evidence document.")
    return document


def load_evidence_tables() -> dict[str, Any]:
    raw = files("optimizemycosts").joinpath("data", "price-evidence-tables.json.gz").read_bytes()
    document = json.loads(gzip.decompress(raw))
    if not isinstance(document, dict) or document.get("schema_version") != _EVIDENCE_SCHEMA:
        raise ValueError("Unsupported price evidence tables.")
    return document


def _component(document: dict[str, Any], region: str, name: str) -> dict[str, Any] | None:
    for offer in document["regions"].get(region, []):
        entry = offer["components"].get(name)
        if entry is not None:
            return entry["candidates"][0] if entry["unique"] and entry["candidates"] else None
    return None


def table_digest(rows: list[list[str]]) -> str:
    """Digest of a reference table. Must match scripts/verify_price_evidence.py."""
    return hashlib.sha256("\n".join("\t".join(row) for row in sorted(rows)).encode("utf-8")).hexdigest()


def _canonical_usd(value: Any) -> str:
    return format(Decimal(str(value)).normalize(), "f")


def _quote_for(pricing: Any, name: str, region: str) -> Any:
    quotes = {
        "nat_gateway_hours": lambda: pricing.nat_gateway_hourly_quote(region),
        "ebs_gp2_storage": lambda: pricing.ebs_storage_quote("gp2", region),
        "ebs_gp3_storage": lambda: pricing.ebs_storage_quote("gp3", region),
        "ebs_gp3_extra_iops": lambda: pricing.ebs_gp3_iops_quote(region),
        "ebs_gp3_extra_throughput": lambda: pricing.ebs_gp3_throughput_quote(region),
        "public_ipv4_in_use": lambda: pricing.public_ipv4_hourly_quote(region),
        "alb_hours": lambda: pricing.load_balancer_hourly_quote("application", region),
        "nlb_hours": lambda: pricing.load_balancer_hourly_quote("network", region),
        "kms_key_month": lambda: pricing.fixed_fee_quote("kms_key", region),
        "secretsmanager_secret_month": lambda: pricing.fixed_fee_quote("secretsmanager_secret", region),
        "cloudwatch_alarm_standard_month": lambda: pricing.fixed_fee_quote("cloudwatch_alarm_standard", region),
        "cloudwatch_alarm_high_resolution_month": lambda: pricing.fixed_fee_quote(
            "cloudwatch_alarm_high_resolution", region,
        ),
        "cloudwatch_alarm_composite_month": lambda: pricing.fixed_fee_quote(
            "cloudwatch_alarm_composite", region,
        ),
        "cloudwatch_dashboard_month": lambda: pricing.fixed_fee_quote(
            "cloudwatch_dashboard", region,
        ),
        "route53_hosted_zone_month": lambda: pricing.fixed_fee_quote(
            "route53_hosted_zone", region,
        ),
        "route53_health_check_aws_month": lambda: pricing.fixed_fee_quote(
            "route53_health_check_aws", region,
        ),
        "route53_profile_hours": lambda: pricing.fixed_fee_quote(
            "route53_profile", region,
        ),
        "wafv2_web_acl_month": lambda: pricing.fixed_fee_quote(
            "wafv2_web_acl", region,
        ),
        "wafv2_web_acl_global_month": lambda: pricing.fixed_fee_quote(
            "wafv2_web_acl_global", region,
        ),
        "dynamodb_provisioned_rcu_hours": lambda: pricing.fixed_fee_quote(
            "dynamodb_provisioned_rcu", region,
        ),
        "dynamodb_provisioned_wcu_hours": lambda: pricing.fixed_fee_quote(
            "dynamodb_provisioned_wcu", region,
        ),
        "vpc_interface_endpoint_hours": lambda: pricing.fixed_fee_quote("vpc_interface_endpoint", region),
        "vpn_connection_hours": lambda: pricing.fixed_fee_quote("vpn_connection", region),
        "transit_gateway_vpc_attachment_hours": lambda: pricing.fixed_fee_quote(
            "transit_gateway_vpc_attachment", region,
        ),
    }
    return quotes[name]()


# Evidence table -> (catalog kind, function building the table key from catalog row attributes).
_TABLE_CATALOG = {
    "ec2_linux_shared": ("ec2_instance", lambda a: a["instanceType"]),
    "rds_open_source": (
        "rds_instance", lambda a: "|".join([a["instanceType"], a["databaseEngine"], a["deploymentOption"]]),
    ),
    "aurora_standard_instance": (
        "aurora_instance", lambda a: "|".join([a["instanceType"], a["databaseEngine"]]),
    ),
    "aurora_io_optimized_instance": (
        "aurora_instance_io_optimized", lambda a: "|".join([a["instanceType"], a["databaseEngine"]]),
    ),
    "elasticache_node": ("elasticache_instance", lambda a: "|".join([a["instanceType"], a["cacheEngine"]])),
    "redshift_node": ("redshift_node", lambda a: a["instanceType"]),
    "opensearch_data_node": ("opensearch_node", lambda a: a["instanceType"]),
    "mq_broker": (
        "mq_broker", lambda a: "|".join([a["instanceType"], a["brokerEngine"], a["deploymentOption"]]),
    ),
}


def _table_quote(pricing: Any, name: str, region: str, key: str) -> Any:
    """The price the product actually selects for one table key, through the public quote method."""
    parts = key.split("|")
    if name == "ec2_linux_shared":
        return pricing.on_demand_hourly_quote(parts[0], region)
    if name == "rds_open_source":
        engine = {"MySQL": "mysql", "PostgreSQL": "postgres", "MariaDB": "mariadb"}[parts[1]]
        return pricing.rds_on_demand_hourly_quote(parts[0], region, multi_az=parts[2] == "Multi-AZ", engine=engine)
    if name in ("aurora_standard_instance", "aurora_io_optimized_instance"):
        engine = {"Aurora MySQL": "aurora-mysql", "Aurora PostgreSQL": "aurora-postgresql"}[parts[1]]
        return pricing.aurora_instance_hourly_quote(
            parts[0], region, engine=engine, io_optimized=name == "aurora_io_optimized_instance",
        )
    if name == "elasticache_node":
        return pricing.elasticache_on_demand_hourly_quote(parts[0], parts[1].lower(), region)
    if name == "redshift_node":
        return pricing.redshift_node_hourly_quote(parts[0], region)
    if name == "mq_broker":
        mode = (
            "SINGLE_INSTANCE" if parts[2] == "Single-AZ"
            else "ACTIVE_STANDBY_MULTI_AZ" if parts[1] == "ActiveMQ"
            else "CLUSTER_MULTI_AZ"
        )
        return pricing.mq_broker_hourly_quote(f"mq.{parts[0]}", parts[1], mode, region)
    return pricing.opensearch_node_hourly_quote(parts[0], region)


def price_evidence_mismatches(
    spec: ModelSpec, document: dict[str, Any], pricing: Any, tables: dict[str, Any] | None = None,
) -> list[str]:
    """Compare the catalog selection with the independent reference for each evidenced region."""
    problems: list[str] = []
    for region in sorted(document["regions"]):
        for name in spec.evidence_components:
            if name in document.get("table_selectors", {}):
                problems.extend(_table_mismatches(name, region, document, pricing, tables))
                continue
            expected = _component(document, region, name)
            if expected is None:
                problems.append(f"{region}/{name}: no unique reference price")
                continue
            if name == "public_ipv4_idle":
                in_use = _component(document, region, "public_ipv4_in_use")
                if in_use is None or Decimal(in_use["usd"]) != Decimal(expected["usd"]):
                    problems.append(f"{region}/{name}: idle and in-use rates differ")
                continue
            quote = _quote_for(pricing, name, region)
            if quote is None:
                problems.append(f"{region}/{name}: catalog has no unique price")
            elif quote.sku != expected["sku"] or Decimal(str(quote.amount)) != Decimal(expected["usd"]):
                problems.append(
                    f"{region}/{name}: catalog {quote.sku}={quote.amount} differs from reference "
                    f"{expected['sku']}={expected['usd']}"
                )
    return problems


def _table_mismatches(
    name: str, region: str, document: dict[str, Any], pricing: Any, tables: dict[str, Any] | None,
) -> list[str]:
    if tables is None:
        return [f"{region}/{name}: reference table is unavailable"]
    table = tables["tables"].get(region, {}).get(name)
    summary = document["tables"].get(region, {}).get(name)
    if table is None or summary is None:
        return [f"{region}/{name}: no reference table"]
    rows = table["rows"]
    if table_digest(rows) != summary["digest"] or len(rows) != summary["count"]:
        return [f"{region}/{name}: reference table does not match its recorded digest"]
    if table["ambiguous_keys"]:
        return [f"{region}/{name}: {len(table['ambiguous_keys'])} reference keys have no unique price"]
    problems: list[str] = []
    # Exact row comparison with the catalog the product reads, in both directions.
    kind, key_of = _TABLE_CATALOG[name]
    catalog_rows: dict[str, list[tuple[str, str]]] = {}
    for row in pricing.catalog_rows(kind):
        if row["attributes"].get("regionCode") == region:
            catalog_rows.setdefault(key_of(row["attributes"]), []).append((row["sku"], _canonical_usd(row["amount"])))
    reference = {key: (sku, usd) for key, sku, usd in rows}
    for key in sorted(set(catalog_rows) - set(reference)):
        problems.append(f"{region}/{name}: catalog has {key} which the reference does not")
    for key in sorted(set(reference) - set(catalog_rows)):
        problems.append(f"{region}/{name}: catalog is missing {key}")
    for key, entries in sorted(catalog_rows.items()):
        if key in reference and entries != [reference[key]]:
            problems.append(f"{region}/{name}: {key} catalog {entries} differs from reference {reference[key]}")
    # What the product actually returns for every key must be the reference row.
    for key, (sku, usd) in reference.items():
        quote = _table_quote(pricing, name, region, key)
        if quote is None:
            problems.append(f"{region}/{name}: product selects no price for {key}")
        elif quote.sku != sku or _canonical_usd(quote.amount) != usd:
            problems.append(f"{region}/{name}: product selects {quote.sku}={quote.amount} for {key}, reference {sku}={usd}")
    return problems[:50]


def evaluate_model(
    resource_type: str,
    schema_attributes: set[str] | None,
    provider_version: str | None,
    pricing: Any | None,
    linked_schema_attributes: dict[str, set[str]] | None = None,
) -> dict[str, Any] | None:
    """Return the verification result for a registered model, or None when unregistered."""
    spec = MODELS.get(resource_type)
    if spec is None:
        return None
    gates: dict[str, dict[str, Any]] = {}
    gates["documents"] = {"passed": bool(spec.documents) and all(d["source"] for d in spec.documents)}

    if schema_attributes is None:
        gates["attribute_review"] = {"passed": False, "reason": "no provider schema was supplied"}
    else:
        unreviewed = sorted(schema_attributes - spec.classified())
        retired = sorted(spec.classified() - schema_attributes)
        gates["attribute_review"] = {
            "passed": not unreviewed,
            "unreviewed_attributes": unreviewed,
            "attributes_not_in_schema": retired,
        }
    if spec.linked:
        problems = []
        for review in spec.linked:
            attributes = (linked_schema_attributes or {}).get(review.resource_type)
            if attributes is None:
                problems.append(f"{review.resource_type}: no provider schema was supplied")
                continue
            unreviewed = sorted(attributes - review.classified())
            if unreviewed:
                problems.append(f"{review.resource_type}: unreviewed attributes {', '.join(unreviewed)}")
        gates["linked_attribute_review"] = {"passed": not problems, "problems": problems}
    gates["provider_version"] = {
        "passed": provider_version == REVIEWED_PROVIDER_VERSION,
        "reviewed": REVIEWED_PROVIDER_VERSION, "reported": provider_version,
    }
    if pricing is None:
        gates["price_evidence"] = {"passed": False, "problems": ["no pricing catalog available"]}
    else:
        try:
            problems = price_evidence_mismatches(spec, load_price_evidence(), pricing, load_evidence_tables())
        except (OSError, ValueError, KeyError, EOFError) as exc:
            problems = [f"price evidence unavailable: {exc}"]
        gates["price_evidence"] = {"passed": not problems, "problems": problems}
    verified = all(gate["passed"] for gate in gates.values())
    return {
        "verified": verified,
        "gates": gates,
        "reviewed_provider_version": REVIEWED_PROVIDER_VERSION,
        "documents": list(spec.documents),
        "limitations": list(spec.limitations),
        "excluded_components": spec.excluded_components(),
        "tests": list(spec.tests),
    }

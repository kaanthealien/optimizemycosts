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

import json
from dataclasses import dataclass
from decimal import Decimal
from importlib.resources import files
from typing import Any

REVIEWED_PROVIDER_VERSION = "6.74.0"
CHECKED_AT = "2026-12-01"

PRICING_VPC = "https://aws.amazon.com/vpc/pricing/"
PRICING_EBS = "https://aws.amazon.com/ebs/pricing/"
DOC_EBS_VOLUME = (
    "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.74.0/"
    "website/docs/r/ebs_volume.html.markdown"
)
PRICING_ELB = "https://aws.amazon.com/elasticloadbalancing/pricing/"
BLOG_IPV4 = "https://aws.amazon.com/blogs/aws/new-aws-public-ipv4-address-charge-public-ip-insights/"
DOC_LB = (
    "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.74.0/"
    "website/docs/r/lb.html.markdown"
)
DOC_EIP = (
    "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v6.74.0/"
    "website/docs/r/eip.html.markdown"
)


@dataclass(frozen=True)
class Component:
    name: str
    kind: str  # priced | usage | external | unmodeled-configuration
    note: str = ""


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

    def classified(self) -> frozenset[str]:
        return self.priced_attributes | self.guard_attributes | self.neutral_attributes

    def excluded_components(self) -> list[dict[str, str]]:
        return [
            {"name": c.name, "kind": c.kind, **({"note": c.note} if c.note else {})}
            for c in self.components if c.kind != "priced"
        ]


def _doc(source: str, claim: str) -> dict[str, str]:
    return {"source": source, "checked_at": CHECKED_AT, "claim": claim}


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
        guard_attributes=frozenset({"address", "ipam_pool_id", "domain", "network_border_group"}),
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
        guard_attributes=frozenset({"outpost_arn", "volume_initialization_rate", "availability_zone"}),
        neutral_attributes=frozenset({
            "arn", "create_time", "encrypted", "final_snapshot", "id", "kms_key_id",
            "multi_attach_enabled", "snapshot_id", "tags", "tags_all", "timeouts", "region",
        }),
        evidence_components=("ebs_gp2_storage", "ebs_gp3_storage"),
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
        guard_attributes=frozenset({"customer_owned_ipv4_pool", "minimum_load_balancer_capacity", "ipam_pools"}),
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
}

EXCLUDED_COMPONENTS: dict[str, list[dict[str, str]]] = {
    name: spec.excluded_components() for name, spec in MODELS.items()
}


def load_price_evidence() -> dict[str, Any]:
    text = files("optimizemycosts").joinpath("data", "price-evidence.json").read_text(encoding="utf-8")
    document = json.loads(text)
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise ValueError("Unsupported price evidence document.")
    return document


def _component(document: dict[str, Any], region: str, name: str) -> dict[str, Any] | None:
    for offer in document["regions"].get(region, []):
        entry = offer["components"].get(name)
        if entry is not None:
            return entry["candidates"][0] if entry["unique"] and entry["candidates"] else None
    return None


def price_evidence_mismatches(
    spec: ModelSpec, document: dict[str, Any], pricing: Any,
) -> list[str]:
    """Compare the catalog selection with the independent reference for each evidenced region."""
    problems: list[str] = []
    quote_for = {
        "nat_gateway_hours": lambda region: pricing.nat_gateway_hourly_quote(region),
        "ebs_gp2_storage": lambda region: pricing.ebs_storage_quote("gp2", region),
        "ebs_gp3_storage": lambda region: pricing.ebs_storage_quote("gp3", region),
        "public_ipv4_in_use": lambda region: pricing.public_ipv4_hourly_quote(region),
        "alb_hours": lambda region: pricing.load_balancer_hourly_quote("application", region),
        "nlb_hours": lambda region: pricing.load_balancer_hourly_quote("network", region),
    }
    for region in sorted(document["regions"]):
        for name in spec.evidence_components:
            expected = _component(document, region, name)
            if expected is None:
                problems.append(f"{region}/{name}: no unique reference price")
                continue
            if name == "public_ipv4_idle":
                in_use = _component(document, region, "public_ipv4_in_use")
                if in_use is None or Decimal(in_use["usd"]) != Decimal(expected["usd"]):
                    problems.append(f"{region}/{name}: idle and in-use rates differ")
                continue
            quote = quote_for[name](region)
            if quote is None:
                problems.append(f"{region}/{name}: catalog has no unique price")
            elif quote.sku != expected["sku"] or Decimal(str(quote.amount)) != Decimal(expected["usd"]):
                problems.append(
                    f"{region}/{name}: catalog {quote.sku}={quote.amount} differs from reference "
                    f"{expected['sku']}={expected['usd']}"
                )
    return problems


def evaluate_model(
    resource_type: str,
    schema_attributes: set[str] | None,
    provider_version: str | None,
    pricing: Any | None,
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
    gates["provider_version"] = {
        "passed": provider_version == REVIEWED_PROVIDER_VERSION,
        "reviewed": REVIEWED_PROVIDER_VERSION, "reported": provider_version,
    }
    if pricing is None:
        gates["price_evidence"] = {"passed": False, "problems": ["no pricing catalog available"]}
    else:
        try:
            problems = price_evidence_mismatches(spec, load_price_evidence(), pricing)
        except (OSError, ValueError, KeyError) as exc:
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

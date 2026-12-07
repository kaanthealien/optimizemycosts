"""Terraform scanner.

Parses ``*.tf`` with python-hcl2 and flags the three cost categories from the
product brief: over-provisioned GPU/CPU instances, unnecessary NAT gateways,
and wrong disk types. Output is purely structural Findings; cost figures are
filled in later by the pricing layer.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Iterator

import hcl2

from optimizemycosts.config import (
    DEFAULT_REGION,
    EXPENSIVE_INSTANCE_FAMILIES,
    GRAVITON_UPGRADES,
    OVERSIZED_COMPUTE_FAMILIES,
    OVERSIZED_RDS_CLASSES,
    RDS_GRAVITON_UPGRADES,
    SUBOPTIMAL_EBS_TYPES,
)
from optimizemycosts.models import Category, Currency, Finding, Severity
from optimizemycosts.pricing.no_direct_charge import (
    CONDITIONAL_NO_DIRECT_CHARGE,
    FAMILY_NO_DIRECT_CHARGE_RESOURCES,
    is_iam_no_direct_charge,
)
from optimizemycosts.pricing.aurora import CLUSTER_REFERENCE, cluster_storage_tier
from optimizemycosts.pricing.price_guards import GUARDS, guard_attributes
from optimizemycosts.pricing.provider_defaults import apply_defaults


def _unquote(value: Any) -> Any:
    """Strip one layer of matching surrounding quotes.

    python-hcl2 8.x keeps the HCL quotes inside string values and keys
    (e.g. the instance_type value is the string '"g5.xlarge"' including the
    quotes). Normalising here lets the rest of the scanner compare plain
    strings.
    """
    if isinstance(value, str) and len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def _scalar(value: Any) -> Any:
    """python-hcl2 sometimes wraps single values in a 1-element list."""
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    return _unquote(value)


def _iter_resources(parsed: dict) -> Iterator[tuple[str, str, dict]]:
    """Yield (resource_type, resource_name, attrs) from a parsed HCL document.

    Handles both possible shapes python-hcl2 may emit for the ``resource``
    block: a dict keyed by type, or a list of such dicts. Keys are unquoted so
    they match plain resource-type names.
    """
    resources = parsed.get("resource", [])
    if isinstance(resources, dict):
        blocks = [resources]
    elif isinstance(resources, list):
        blocks = resources
    else:
        return

    for block in blocks:
        if not isinstance(block, dict):
            continue
        for rtype, named in block.items():
            if not isinstance(named, dict):
                continue
            rtype = _unquote(rtype)
            for rname, attrs in named.items():
                if isinstance(attrs, dict):
                    yield rtype, _unquote(rname), attrs


class TerraformScanner:
    name = "terraform"

    def __init__(self, region: str = DEFAULT_REGION) -> None:
        self.region = region

    def scan(self, root: Path) -> list[Finding]:
        findings: list[Finding] = []
        for tf in sorted(root.rglob("*.tf")) + sorted(root.rglob("*.hcl")):
            if any(
                part in tf.parts
                for part in (
                    ".terraform",
                    ".terragrunt-cache",
                    ".git",
                    ".venv",
                    "venv",
                    "node_modules",
                )
            ):
                continue
            try:
                with tf.open() as fh:
                    parsed = hcl2.load(fh)
            except Exception as exc:  # malformed HCL
                findings.append(
                    Finding(
                        category=Category.STORAGE,
                        severity=Severity.LOW,
                        title="Terraform parse error",
                        description=f"Could not parse {tf.name}: {exc}",
                        file=str(tf.relative_to(root)) if root in tf.parents or tf != root else str(tf),
                        recommendation="Fix HCL syntax so this file can be analyzed.",
                    )
                )
                continue
            findings.extend(self._scan_document(parsed, tf, root))
        return findings

    def _scan_document(self, parsed: dict, tf: Path, root: Path) -> list[Finding]:
        findings: list[Finding] = []
        rel = str(tf.relative_to(root)) if tf != root else str(tf)
        for rtype, rname, attrs in _iter_resources(parsed):
            findings.extend(self._scan_resource(rtype, rname, attrs, rel))
        return findings

    def _scan_resource(
        self, rtype: str, rname: str, attrs: dict, file: str
    ) -> list[Finding]:
        handler = self._HANDLERS.get(rtype)
        if handler is None:
            return []
        return handler(self, rtype, rname, attrs, file)

    # --- resource handlers ------------------------------------------------

    def _handle_instance(
        self, rtype: str, rname: str, attrs: dict, file: str
    ) -> list[Finding]:
        findings: list[Finding] = []
        instance_type = str(_scalar(attrs.get("instance_type", ""))).strip()
        if not instance_type:
            return findings

        family = instance_type.split(".")[0].lower()
        expensive_note = EXPENSIVE_INSTANCE_FAMILIES.get(family)
        if expensive_note:
            findings.append(
                Finding(
                    category=Category.OVER_PROVISIONING,
                    severity=Severity.LOW,
                    title=f"GPU/accelerator instance type {instance_type} declared",
                    description=(
                        f"{rname} declares {instance_type}. {expensive_note}. "
                        "This scan cannot determine whether the accelerator is needed."
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation=(
                        "Check utilization and workload requirements before testing "
                        "a smaller instance or an alternative inference setup."
                    ),
                    meta={"instance_type": instance_type, "family": family},
                )
            )
        elif instance_type.lower() in OVERSIZED_COMPUTE_FAMILIES:
            findings.append(
                Finding(
                    category=Category.OVER_PROVISIONING,
                    severity=Severity.LOW,
                    title=f"Large compute instance {instance_type} declared",
                    description=(
                        f"{rname} declares {instance_type} "
                        f"({OVERSIZED_COMPUTE_FAMILIES[instance_type.lower()]}). "
                        "Utilization is not available in this scan."
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation="Review monitoring data before choosing a smaller size or autoscaling.",
                    meta={"instance_type": instance_type},
                )
            )
        elif family in GRAVITON_UPGRADES:
            target_family, reason = GRAVITON_UPGRADES[family]
            target_type = instance_type.replace(family, target_family, 1)
            doc_url = "https://aws.amazon.com/ec2/pricing/on-demand/"
            findings.append(
                Finding(
                    category=Category.OVER_PROVISIONING,
                    severity=Severity.LOW,
                    title=f"Possible Graviton alternative for {instance_type}",
                    description=f"{rname} declares {instance_type}. {reason}",
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation=(
                        f"Compare {target_type} pricing and verify application compatibility "
                        "before considering a migration."
                    ),
                    evidence=f"{rname}; instance_type={instance_type}; AWS reference: {doc_url}",
                    assumptions=["Assumes On-Demand pricing in region."],
                    meta={
                        "instance_type": instance_type,
                        "alternative": target_type,
                        "documentation_url": doc_url,
                    },
                )
            )

        # disk types on the instance itself
        for key in ("root_block_device", "ebs_block_device"):
            blocks = attrs.get(key)
            if isinstance(blocks, dict):
                blocks = [blocks]
            if not isinstance(blocks, list):
                continue
            for bd in blocks:
                if isinstance(bd, dict):
                    findings.extend(
                        self._ebs_findings(bd, file, rtype, rname, context=key)
                    )
        return findings

    def _handle_nat_gateway(
        self, rtype: str, rname: str, attrs: dict, file: str
    ) -> list[Finding]:
        return [
            Finding(
                category=Category.NETWORKING,
                severity=Severity.LOW,
                title=f"NAT Gateway '{rname}' adds recurring cost",
                description=(
                    "NAT Gateway charges depend on region, running hours, and data processed. "
                    "This scan cannot determine its actual monthly cost from this resource alone."
                ),
                file=file,
                resource_type=rtype,
                resource_name=rname,
                region=self.region,
                current_currency=Currency.USD,
                recommendation=(
                    "Review traffic, availability requirements, and endpoint costs before "
                    "considering a change; do not remove a gateway based on this finding alone."
                ),
            )
        ]

    def _handle_ebs_volume(
        self, rtype: str, rname: str, attrs: dict, file: str
    ) -> list[Finding]:
        return self._ebs_findings(attrs, file, rtype, rname, context="volume")

    def _ebs_findings(
        self, attrs: dict, file: str, rtype: str, rname: str, context: str
    ) -> list[Finding]:
        out: list[Finding] = []
        # aws_ebs_volume uses "type"; block devices use "volume_type".
        raw_type = attrs.get("volume_type", attrs.get("type", ""))
        vol_type = str(_scalar(raw_type)).strip().lower()
        if vol_type in SUBOPTIMAL_EBS_TYPES:
            doc_url = "https://aws.amazon.com/ebs/pricing/"
            out.append(
                Finding(
                    category=Category.STORAGE,
                    severity=Severity.LOW,
                    title=f"EBS type '{vol_type}' to review ({context})",
                    description=(
                        f"{rname} uses {vol_type}. "
                        f"{SUBOPTIMAL_EBS_TYPES[vol_type]}"
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation=(
                        "Compare cost and performance for the configured size and IOPS "
                        "before changing the volume type."
                    ),
                    evidence=f"{rname}; volume_type={vol_type}; AWS reference: {doc_url}",
                    assumptions=["gp3 offers up to 20% lower price than gp2 with baseline 3,000 IOPS."],
                    meta={"volume_type": vol_type, "documentation_url": doc_url},
                )
            )
        return out

    def _handle_db_instance(
        self, rtype: str, rname: str, attrs: dict, file: str
    ) -> list[Finding]:
        findings: list[Finding] = []
        instance_class = str(_scalar(attrs.get("instance_class", ""))).strip().lower()
        engine = str(_scalar(attrs.get("engine", ""))).strip()
        multi_az_val = _scalar(attrs.get("multi_az", False))
        multi_az = multi_az_val is True or str(multi_az_val).lower() == "true"
        storage_type = str(_scalar(attrs.get("storage_type", ""))).strip().lower()

        # Multi-AZ is an availability choice with a cost tradeoff, not automatically waste.
        if multi_az:
            findings.append(
                Finding(
                    category=Category.OVER_PROVISIONING,
                    severity=Severity.LOW,
                    title=f"Multi-AZ enabled on database '{rname}'",
                    description=(
                        f"Database '{rname}' uses Multi-AZ. It can improve availability "
                        "but changes cost; whether it is appropriate depends on the environment."
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation=(
                        "Review availability requirements; use Single-AZ only when it "
                        "meets the environment's recovery objectives."
                    ),
                    meta={"instance_type": instance_class, "multi_az": True, "engine": engine},
                )
            )

        # 2. Graviton upgrade ("ucuzunun da ucuzu")
        parts = instance_class.split(".")
        if len(parts) >= 2:
            family_prefix = f"{parts[0]}.{parts[1]}"
            if family_prefix in RDS_GRAVITON_UPGRADES:
                target_prefix, reason = RDS_GRAVITON_UPGRADES[family_prefix]
                target_class = instance_class.replace(family_prefix, target_prefix, 1)
                doc_url = "https://aws.amazon.com/rds/pricing/"
                findings.append(
                    Finding(
                        category=Category.OVER_PROVISIONING,
                        severity=Severity.LOW,
                        title=f"Possible Graviton alternative for DB {instance_class}",
                        description=f"'{rname}' declares {instance_class}. {reason}",
                        file=file,
                        resource_type=rtype,
                        resource_name=rname,
                        region=self.region,
                        recommendation=(
                            f"Compare '{target_class}' pricing and verify engine/version compatibility "
                            "before considering a migration."
                        ),
                        evidence=f"{rname}; instance_class={instance_class}; AWS reference: {doc_url}",
                        assumptions=["Assumes On-Demand DB instance pricing in region."],
                        meta={
                            "instance_type": instance_class,
                            "alternative": target_class,
                            "engine": engine,
                            "documentation_url": doc_url,
                        },
                    )
                )

        # 3. Oversized RDS
        if instance_class in OVERSIZED_RDS_CLASSES:
            findings.append(
                Finding(
                    category=Category.OVER_PROVISIONING,
                    severity=Severity.LOW,
                    title=f"Large database instance {instance_class} declared",
                    description=(
                        f"'{rname}' declares {instance_class}. Workload utilization is "
                        "not available in this scan."
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation="Review database monitoring data before selecting a smaller class.",
                    meta={"instance_type": instance_class, "engine": engine},
                )
            )

        # 4. Storage type (gp2 vs gp3)
        if storage_type in SUBOPTIMAL_EBS_TYPES:
            doc_url = "https://aws.amazon.com/rds/pricing/"
            findings.append(
                Finding(
                    category=Category.STORAGE,
                    severity=Severity.LOW,
                    title=f"Database storage type '{storage_type}' to review",
                    description=f"'{rname}' uses {storage_type}. {SUBOPTIMAL_EBS_TYPES[storage_type]}",
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation=(
                        "Compare supported storage options for this allocated size and required "
                        "performance before changing the storage type."
                    ),
                    evidence=f"{rname}; storage_type={storage_type}; AWS reference: {doc_url}",
                    assumptions=["gp3 offers cost and throughput benefits over gp2 for RDS storage."],
                    meta={"storage_type": storage_type, "documentation_url": doc_url},
                )
            )

        return findings

    def _handle_lambda(
        self, rtype: str, rname: str, attrs: dict, file: str
    ) -> list[Finding]:
        findings: list[Finding] = []
        raw_arch = attrs.get("architectures")
        if raw_arch is None:
            archs = ["x86_64"]
        elif isinstance(raw_arch, str):
            archs = [_unquote(raw_arch).lower()]
        elif isinstance(raw_arch, list):
            archs = [_unquote(a).lower() for a in raw_arch if isinstance(a, str)]
        else:
            archs = []

        if archs == ["x86_64"]:
            findings.append(
                Finding(
                    category=Category.OVER_PROVISIONING,
                    severity=Severity.LOW,
                    title=f"Lambda '{rname}' declares x86_64 architecture",
                    description=(
                        f"Function '{rname}' does not declare arm64. ARM pricing and "
                        "performance may differ; runtime and dependencies must support it."
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation=(
                        "Check runtime and dependency compatibility, then benchmark arm64 "
                        "before changing architectures."
                    ),
                )
            )
        return findings

    def _handle_s3_bucket(
        self, rtype: str, rname: str, attrs: dict, file: str
    ) -> list[Finding]:
        findings: list[Finding] = []
        lifecycle = attrs.get("lifecycle_rule")
        if not lifecycle:
            findings.append(
                Finding(
                    category=Category.STORAGE,
                    severity=Severity.LOW,
                    title=f"No inline lifecycle rule found on S3 bucket '{rname}'",
                    description=(
                        f"Bucket '{rname}' has no inline lifecycle rule in this resource block. "
                        "Separate lifecycle resources and object usage are not evaluated."
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation=(
                        "Review object access and retention requirements before adding "
                        "a lifecycle transition or expiration rule."
                    ),
                )
            )
        return findings

    _HANDLERS = {
        "aws_instance": _handle_instance,
        "aws_nat_gateway": _handle_nat_gateway,
        "aws_ebs_volume": _handle_ebs_volume,
        "aws_db_instance": _handle_db_instance,
        "aws_lambda_function": _handle_lambda,
        "aws_s3_bucket": _handle_s3_bucket,
    }


class TerraformPlanScanner:
    """Analyze changed AWS resources from local ``terraform show -json`` plans."""

    name = "terraform-plan"
    PLAN_JSON_PATTERNS = ("plan.json", "*.plan.json", "*.tfplan.json")
    GENERATED_DIRECTORIES = {
        ".git",
        ".terraform",
        ".terragrunt-cache",
        ".venv",
        "venv",
        "node_modules",
    }
    NO_DIRECT_CHARGE_RESOURCES = {
        "aws_ecs_cluster": (
            "An ECS cluster has no separate charge; compute and task resources are billed separately.",
            "https://aws.amazon.com/ecs/pricing/",
        ),
        "aws_ecs_task_definition": (
            "An ECS task definition has no direct charge; Fargate CPU and memory are billed when tasks run.",
            "https://aws.amazon.com/ecs/pricing/",
        ),
        "aws_elasticache_subnet_group": (
            "An ElastiCache subnet group has no direct charge; cache nodes are priced separately.",
            "https://aws.amazon.com/elasticache/pricing/",
        ),
        "aws_internet_gateway": (
            "An internet gateway has no direct hourly charge.",
            "https://aws.amazon.com/vpc/faqs/",
        ),
        "aws_route_table": (
            "A VPC route table has no direct charge.",
            "https://aws.amazon.com/vpc/faqs/",
        ),
        "aws_route_table_association": (
            "A route table association has no direct charge.",
            "https://aws.amazon.com/vpc/faqs/",
        ),
        "aws_security_group": (
            "A security group has no direct charge.",
            "https://aws.amazon.com/vpc/faqs/",
        ),
        "aws_subnet": (
            "A subnet has no direct charge.",
            "https://aws.amazon.com/vpc/faqs/",
        ),
        "aws_vpc": (
            "A VPC has no direct charge.",
            "https://aws.amazon.com/vpc/faqs/",
        ),
    }
    NO_DIRECT_CHARGE_RESOURCES = {**FAMILY_NO_DIRECT_CHARGE_RESOURCES, **NO_DIRECT_CHARGE_RESOURCES}
    IAM_DOCUMENTATION_URL = "https://aws.amazon.com/iam/faqs/"
    CLOUDWATCH_PRICING_URL = "https://aws.amazon.com/cloudwatch/pricing/"

    def __init__(self, region: str = DEFAULT_REGION) -> None:
        self.region = region
        self.terraform_scanner = TerraformScanner(region=region)
        self.unsupported_resource_changes = 0
        self.plan_files: list[Path] = []

    def scan(
        self, plan_files: list[Path], *,
        scenario_handler: Callable[[str, str, list, dict, str, str | None], Finding | None] | None = None,
    ) -> list[Finding]:
        findings: list[Finding] = []
        self.unsupported_resource_changes = 0
        self.plan_files = self._expand_plan_files(plan_files)
        if not self.plan_files:
            raise ValueError(
                "No plan JSON files found. Directories are searched for plan.json, "
                "*.plan.json, and *.tfplan.json files."
            )

        for plan_file in self.plan_files:
            try:
                plan = json.loads(plan_file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"Could not read Terraform plan JSON '{plan_file}': {exc}") from exc

            if not isinstance(plan, dict) or not str(plan.get("format_version", "")).startswith("1."):
                raise ValueError(
                    f"Unsupported Terraform plan JSON format in '{plan_file}'. "
                    "Expected a Terraform show -json format_version 1.x document."
                )
            changes = plan.get("resource_changes")
            if not isinstance(changes, list):
                raise ValueError(
                    f"Terraform plan JSON '{plan_file}' has no resource_changes array."
                )
            address_regions = self._address_region_map(plan)
            scenario_regions = self._scenario_provider_regions(plan) if scenario_handler is not None else {}
            resource_expressions = self._resource_configuration_expressions(plan)
            plan_source_id = hashlib.sha256(
                str(plan_file.resolve()).encode("utf-8")
            ).hexdigest()
            ecs_tasks: dict[str, dict[tuple[str | None, str], list[dict]]] = {
                "before": {}, "after": {},
            }
            for change in changes:
                if (
                    not isinstance(change, dict)
                    or change.get("mode") != "managed"
                    or change.get("type") != "aws_ecs_task_definition"
                    or not isinstance(change.get("address"), str)
                    or not isinstance(change.get("change"), dict)
                ):
                    continue
                task_change = change["change"]
                actions = task_change.get("actions")
                if not isinstance(actions, list) or not (
                    actions == ["no-op"] or any(a in {"create", "update", "delete"} for a in actions)
                ):
                    continue
                address = change["address"]
                task_meta = _ecs_task_metadata(
                    task_change, address_regions.get(address) or self.region, plan_source_id
                )
                for side in ("before", "after"):
                    arn = task_meta[f"{side}_ecs_arn"]
                    region = task_meta[f"{side}_ecs_region"]
                    if not isinstance(arn, str) or not arn:
                        continue
                    ecs_tasks[side].setdefault((region, arn), []).append({
                        "address": address,
                        "cpu_units": task_meta[f"{side}_ecs_cpu_units"],
                        "memory_mib": task_meta[f"{side}_ecs_memory_mib"],
                        "architecture": task_meta[f"{side}_ecs_architecture"],
                    })
            aurora_clusters = self._aurora_cluster_tiers(changes, resource_expressions)
            for change in changes:
                if not isinstance(change, dict) or change.get("mode") != "managed":
                    continue
                resource_type = change.get("type")
                if not isinstance(resource_type, str) or not resource_type.startswith("aws_"):
                    continue
                change_data = change.get("change")
                if not isinstance(change_data, dict):
                    continue
                actions = change_data.get("actions", [])
                if not isinstance(actions, list):
                    continue
                address = str(change.get("address") or change.get("name") or resource_type)
                if not any(action in {"create", "update", "delete"} for action in actions):
                    # An unchanged Aurora instance still changes price when its cluster changes storage type.
                    if not (
                        resource_type == "aws_rds_cluster_instance" and actions == ["no-op"]
                        and len({tier for tier, _engine in self._aurora_instance_tiers(
                            address, _expressions_for(resource_expressions, address), aurora_clusters,
                        )}) > 1
                    ):
                        continue
                try:
                    plan_location = str(plan_file.resolve().relative_to(Path.cwd()))
                except ValueError:
                    plan_location = plan_file.name
                resource_region = address_regions.get(address) or self.region
                if scenario_handler is not None:
                    base_address = re.sub(r'\[(?:[0-9]+|"(?:[^"\\]|\\.)*")\]', "", address)
                    scenario_region = scenario_regions.get(base_address, resource_region)
                    scenario = scenario_handler(
                        resource_type, address, actions, change_data, plan_location, scenario_region
                    )
                    if scenario is not None:
                        findings.append(scenario)
                        continue
                if (
                    is_iam_no_direct_charge(resource_type)
                    or resource_type in self.NO_DIRECT_CHARGE_RESOURCES
                ):
                    if is_iam_no_direct_charge(resource_type):
                        description = (
                            "AWS IAM roles, policies, and related identity resources "
                            "have no direct metered price. Services configured to use "
                            "these identities are evaluated separately."
                        )
                        documentation_url = self.IAM_DOCUMENTATION_URL
                    else:
                        description, documentation_url = self.NO_DIRECT_CHARGE_RESOURCES[
                            resource_type
                        ]
                    description += f" AWS reference: {documentation_url}"
                    resource_meta = {
                        "plan_address": address,
                        "plan_actions": actions,
                        "source_kind": "terraform-plan-json",
                        "pricing_support": "no-direct-charge",
                        "documentation_url": documentation_url,
                    }
                    if resource_type == "aws_ecs_task_definition":
                        resource_meta.update(
                            _ecs_task_metadata(change_data, resource_region, plan_source_id)
                        )
                    findings.append(
                        Finding(
                            category=Category.COST_CHANGE,
                            severity=Severity.INFO,
                            title=f"'{address}' has no direct AWS service charge",
                            description=description,
                            file=plan_location,
                            resource_type=resource_type,
                            resource_name=address,
                            region=resource_region,
                            current_monthly_cost=0.0,
                            optimized_monthly_cost=0.0,
                            recommendation=(
                                "Review dependent service usage separately; this finding "
                                "represents only this resource's direct charge."
                            ),
                            evidence=(
                                f"{address}; actions={','.join(actions)}; "
                                "resource has no direct service charge; "
                                f"AWS reference: {documentation_url}"
                            ),
                            assumptions=[
                                "Only this resource's direct AWS service charge is represented."
                            ],
                            meta=resource_meta,
                        )
                    )
                    continue
                if resource_type == "aws_flow_log":
                    url = "https://docs.aws.amazon.com/vpc/latest/userguide/flow-logs.html#flow-logs-pricing"
                    findings.append(
                        Finding(
                            category=Category.COST_CHANGE,
                            severity=Severity.INFO,
                            title=f"VPC Flow Logs usage cost for '{address}' is unknown",
                            description=(
                                "Publishing flow logs incurs vended-log ingestion and archival charges; "
                                "the plan does not contain the quantities required to estimate them."
                            ),
                            file=plan_location,
                            resource_type=resource_type,
                            resource_name=address,
                            region=resource_region,
                            recommendation="Estimate vended-log usage and destination charges separately.",
                            evidence=f"{address}; actions={','.join(actions)}; AWS reference: {url}",
                            assumptions=["Log volumes and destination charges are not estimated."],
                            meta={
                                "plan_address": address,
                                "plan_actions": actions,
                                "source_kind": "terraform-plan-json",
                                "pricing_support": "usage-based-unpriced",
                                "documentation_url": url,
                            },
                        )
                    )
                    continue
                if resource_type == "aws_cloudwatch_log_group":
                    retention = (
                        change_data.get("after", {}).get("retention_in_days")
                        if isinstance(change_data.get("after"), dict)
                        else None
                    )
                    retention_note = (
                        f" The plan specifies {retention} days of retention."
                        if isinstance(retention, int) and retention > 0
                        else ""
                    )
                    findings.append(
                        Finding(
                            category=Category.COST_CHANGE,
                            severity=Severity.INFO,
                            title=f"CloudWatch Logs usage cost for '{address}' is unknown",
                            description=(
                                "CloudWatch Logs charges depend on ingested and stored data; "
                                "the plan does not include those usage quantities."
                                + retention_note
                                + f" AWS pricing reference: {self.CLOUDWATCH_PRICING_URL}"
                            ),
                            file=plan_location,
                            resource_type=resource_type,
                            resource_name=address,
                            region=resource_region,
                            recommendation=(
                                "Estimate log ingestion in GB per month and retained storage "
                                "before including CloudWatch Logs in a cost total."
                            ),
                            evidence=(
                                f"{address}; actions={','.join(actions)}; "
                                "ingestion and stored log volumes are not present in the plan; "
                                f"AWS pricing reference: {self.CLOUDWATCH_PRICING_URL}"
                            ),
                            assumptions=[
                                "Log ingestion and storage are usage-based and cannot be derived "
                                "from Terraform configuration alone."
                            ],
                            meta={
                                "plan_address": address,
                                "plan_actions": actions,
                                "source_kind": "terraform-plan-json",
                                "pricing_support": "usage-based-unpriced",
                                "retention_in_days": retention,
                                "documentation_url": self.CLOUDWATCH_PRICING_URL,
                            },
                        )
                    )
                    continue
                if resource_type not in self.terraform_scanner._HANDLERS and resource_type not in {
                    "aws_instance",
                    "aws_db_instance",
                    "aws_elasticache_replication_group",
                    "aws_ecs_task_definition",
                    "aws_ecs_service",
                    "aws_eip",
                    "aws_lb",
                    "aws_redshift_cluster",
                    "aws_opensearch_domain",
                    "aws_rds_cluster_instance",
                    *_FIXED_FEE_PLAN_LABELS,
                }:
                    self.unsupported_resource_changes += 1
                    findings.append(
                        Finding(
                            category=Category.COST_CHANGE,
                            severity=Severity.INFO,
                            title=f"No price model for '{address}'",
                            description=(
                                f"The plan changes {resource_type}, but this resource has no "
                                "supported price model. No cost estimate was produced."
                            ),
                            file=plan_location,
                            resource_type=resource_type,
                            resource_name=address,
                            region=resource_region,
                            recommendation=(
                                "Review the resource's official AWS pricing and workload "
                                "quantities; do not interpret a missing estimate as zero cost."
                            ),
                            evidence=(
                                f"{address}; actions={','.join(actions)}; "
                                "resource type has no pricing adapter"
                            ),
                            assumptions=[
                                "The resource change is visible in the plan, but its costs are not estimated."
                            ],
                            meta={
                                "plan_address": address,
                                "plan_actions": actions,
                                "source_kind": "terraform-plan-json",
                                "pricing_support": "unsupported",
                            },
                        )
                    )
                    continue

                before = change_data.get("before")
                after = change_data.get("after")
                before = before if isinstance(before, dict) else None
                after = after if isinstance(after, dict) else None
                if resource_type == "aws_opensearch_domain":
                    unknown = change_data.get("after_unknown")
                    unknown = unknown if isinstance(unknown, dict) else {}
                    unknown_cluster = unknown.get("cluster_config")
                    if isinstance(unknown_cluster, list):
                        unknown_cluster = unknown_cluster[0] if len(unknown_cluster) == 1 else True
                    cluster_unknown = (
                        unknown_cluster is True
                        or isinstance(unknown_cluster, dict) and any(
                            unknown_cluster.get(key) is not None and unknown_cluster.get(key) is not False
                            for key in (
                                "instance_type", "instance_count", "dedicated_master_enabled",
                                "dedicated_master_type", "dedicated_master_count", "warm_enabled",
                                "warm_type", "warm_count",
                            )
                        )
                        or unknown_cluster is not None and not isinstance(unknown_cluster, (bool, dict))
                    )
                    before_region = (
                        before.get("region") if before.get("region") is not None else resource_region
                    ) if before is not None else None
                    after_region = (
                        after.get("region") if after.get("region") is not None else resource_region
                    ) if after is not None else None
                    region_change = before is not None and after is not None and before_region != after_region
                    def valid_region(value: Any) -> bool:
                        return isinstance(value, str) and bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", value))
                    if before is not None and (region_change or not valid_region(before_region)):
                        before = {**before, "cluster_config": None}
                    if after is not None and (
                        region_change or not valid_region(after_region)
                        or unknown.get("region") is not None and unknown.get("region") is not False
                        or cluster_unknown
                    ):
                        after = {**after, "cluster_config": None, "_opensearch_pricing_unknown": True}
                    if valid_region(after_region if after is not None else before_region):
                        resource_region = after_region if after is not None else before_region
                    findings.append(
                        Finding(
                            category=Category.COST_CHANGE,
                            severity=Severity.INFO,
                            title=f"OpenSearch additional costs for '{address}' are unknown",
                            description=(
                                "Dedicated main, warm and coordinator nodes, storage, extended support, "
                                "and other usage charges are not estimated."
                            ),
                            file=plan_location,
                            resource_type=resource_type,
                            resource_name=address,
                            region=resource_region,
                            recommendation="Estimate additional nodes, storage and other usage separately.",
                            evidence=f"{address}; actions={','.join(actions)}; additional charges are unknown",
                            assumptions=["Only data-node hours are estimated separately."],
                            meta={
                                "plan_address": address,
                                "plan_actions": actions,
                                "source_kind": "terraform-plan-json",
                                "pricing_support": "usage-based-unpriced",
                                "documentation_url": "https://aws.amazon.com/opensearch-service/pricing/",
                            },
                        )
                    )
                if resource_type == "aws_redshift_cluster":
                    unknown = change_data.get("after_unknown")
                    unknown = unknown if isinstance(unknown, dict) else {}
                    before_region = (before.get("region") or resource_region) if before else None
                    after_region = (after.get("region") or resource_region) if after else None
                    known_regions = {
                        value for value in (before_region, after_region)
                        if isinstance(value, str) and value
                    }
                    if len(known_regions) == 1:
                        resource_region = next(iter(known_regions))
                    if before is not None and len(known_regions) > 1:
                        before = dict(before)
                        before["node_type"] = None
                    if after is not None:
                        after = dict(after)
                        for key in ("node_type", "cluster_type", "number_of_nodes", "multi_az"):
                            if unknown.get(key) is True:
                                after[key] = None
                        if unknown.get("region") is True or len(known_regions) > 1:
                            after["node_type"] = None
                        if len(known_regions) > 1 or any(
                            unknown.get(key) is True
                            for key in ("node_type", "cluster_type", "number_of_nodes", "multi_az", "region")
                        ):
                            after["_redshift_pricing_unknown"] = True
                    findings.append(
                        Finding(
                            category=Category.COST_CHANGE,
                            severity=Severity.INFO,
                            title=f"Redshift usage costs for '{address}' are unknown",
                            description=(
                                "Managed storage, snapshots, concurrency scaling, and other "
                                "usage-based charges are not determined from the plan."
                            ),
                            file=plan_location,
                            resource_type=resource_type,
                            resource_name=address,
                            region=resource_region,
                            recommendation="Estimate managed storage and other usage separately.",
                            evidence=f"{address}; actions={','.join(actions)}; usage quantities are unknown",
                            assumptions=["Only provisioned compute node-hours are estimated separately."],
                            meta={
                                "plan_address": address,
                                "plan_actions": actions,
                                "source_kind": "terraform-plan-json",
                                "pricing_support": "usage-based-unpriced",
                                "documentation_url": "https://aws.amazon.com/redshift/pricing/",
                            },
                        )
                    )
                if resource_type == "aws_lb":
                    unknown = change_data.get("after_unknown")
                    if after is not None and isinstance(unknown, dict) and unknown.get("load_balancer_type") is True:
                        after = dict(after)
                        after.pop("load_balancer_type", None)
                    findings.append(
                        Finding(
                            category=Category.COST_CHANGE,
                            severity=Severity.INFO,
                            title=f"Load balancer usage cost for '{address}' is unknown",
                            description=(
                                "Load balancer capacity-unit and related usage charges "
                                "cannot be determined from the plan."
                            ),
                            file=plan_location,
                            resource_type=resource_type,
                            resource_name=address,
                            region=resource_region,
                            recommendation="Estimate capacity units and related usage separately.",
                            evidence=f"{address}; actions={','.join(actions)}; capacity-unit usage is unknown",
                            assumptions=[
                                "The fixed-hour estimate does not include usage-based charges."
                            ],
                            meta={
                                "plan_address": address,
                                "plan_actions": actions,
                                "source_kind": "terraform-plan-json",
                                "pricing_support": "usage-based-unpriced",
                                "documentation_url": "https://aws.amazon.com/elasticloadbalancing/pricing/",
                            },
                        )
                    )
                expressions = _expressions_for(resource_expressions, address)
                # Provider v6 resources can override the provider region with their own `region` argument.
                region_override: dict[str, str] = {}
                region_unknown: dict[str, bool] = {}
                for side, side_values in (("before", before), ("after", after)):
                    if side_values is None:
                        continue
                    value = side_values.get("region")
                    if isinstance(value, str) and _AWS_REGION.fullmatch(value):
                        region_override[side] = value
                    elif value not in (None, "") or (
                        _mask_state(change_data, side, "region")
                        and (expressions is None or "region" in expressions)
                    ):
                        region_unknown[side] = True
                if "after" in region_override:
                    resource_region = region_override["after"]
                elif after is None and "before" in region_override:
                    resource_region = region_override["before"]
                configured = frozenset(expressions) if expressions is not None else None
                # 1. Priced arguments that are unknown or sensitive are never used (or leaked).
                for side in ("before", "after"):
                    values = before if side == "before" else after
                    if values is None:
                        continue
                    safe_values = dict(values)
                    for field in _PRICED_ARGUMENTS.get(resource_type, ()):
                        if _mask_state(change_data, side, field):
                            safe_values[field] = None
                    if side == "before":
                        before = safe_values
                    else:
                        after = safe_values
                # 2. Documented provider defaults, only where the configuration provably omits the argument.
                if after is not None:
                    after = apply_defaults(resource_type, after, configured)
                # 3. Unmodeled price drivers that are set, unknown or sensitive make the price unknown.
                #    An unset computed argument is also unknown in a plan, so unknown only blocks when
                #    the argument is configured (or the configuration is unavailable).
                if resource_type in _PRICE_BLOCKERS:
                    for side in ("before", "after"):
                        values = before if side == "before" else after
                        if values is None:
                            continue
                        safe_values = dict(values)
                        for field in _PRICE_BLOCKERS[resource_type]:
                            if _mask_state(change_data, side, field) and (
                                configured is None or field in configured
                            ):
                                safe_values[field] = _UNKNOWN_VALUE
                        if side == "before":
                            before = safe_values
                        else:
                            after = safe_values
                if resource_type == "aws_rds_cluster_instance":
                    (before_tier, before_engine), (after_tier, after_engine) = self._aurora_instance_tiers(
                        address, expressions, aurora_clusters,
                    )
                    # The instance engine must be its cluster's engine; otherwise the pair is not understood.
                    if before is not None:
                        before = {**before, "_aurora_tier": before_tier if before.get("engine") == before_engine else None}
                    if after is not None:
                        after = {**after, "_aurora_tier": after_tier if after.get("engine") == after_engine else None}
                if resource_type == "aws_vpc_endpoint" and _gateway_endpoints_only(before, after):
                    description, documentation_url, _ = CONDITIONAL_NO_DIRECT_CHARGE[resource_type]
                    findings.append(
                        Finding(
                            category=Category.COST_CHANGE,
                            severity=Severity.INFO,
                            title=f"'{address}' has no direct AWS service charge",
                            description=f"{description} AWS reference: {documentation_url}",
                            file=plan_location,
                            resource_type=resource_type,
                            resource_name=address,
                            region=resource_region,
                            current_monthly_cost=0.0,
                            optimized_monthly_cost=0.0,
                            recommendation=(
                                "Review dependent service usage separately; this finding "
                                "represents only this resource's direct charge."
                            ),
                            evidence=(
                                f"{address}; actions={','.join(actions)}; vpc_endpoint_type=Gateway; "
                                f"AWS reference: {documentation_url}"
                            ),
                            assumptions=["Only this resource's direct AWS service charge is represented."],
                            meta={
                                "plan_address": address,
                                "plan_actions": actions,
                                "source_kind": "terraform-plan-json",
                                "pricing_support": "no-direct-charge",
                                "documentation_url": documentation_url,
                            },
                        )
                    )
                    continue
                if after is not None:
                    for finding in self.terraform_scanner._scan_resource(
                        resource_type, address, after, plan_location
                    ):
                        finding.region = resource_region
                        finding.meta.update(
                            {
                                "plan_address": address,
                                "plan_actions": actions,
                                "source_kind": "terraform-plan-json",
                            }
                        )
                        finding.evidence = self._resource_evidence(
                            address, resource_type, after, actions
                        )
                        finding.assumptions = [
                            "Based on planned values; this plan has not necessarily been applied.",
                            "Runtime utilization is not available in a plan file.",
                        ]
                        findings.append(finding)

                cost_change = self._cost_change_finding(
                    plan_location, resource_type, address, actions, before, after
                )
                if cost_change is not None:
                    cost_change.region = resource_region
                    cost_change.meta.update({
                        "before_region": region_override.get("before"),
                        "after_region": region_override.get("after"),
                        "before_region_unknown": region_unknown.get("before", False),
                        "after_region_unknown": region_unknown.get("after", False),
                    })
                    if resource_type == "aws_ecs_service":
                        cost_change.meta["plan_source_id"] = plan_source_id
                        cost_change.meta["before_ecs_region"] = _ecs_region(
                            before or {}, resource_region
                        )
                        unknown = change_data.get("after_unknown")
                        unknown = unknown if isinstance(unknown, dict) else {}
                        cost_change.meta["after_ecs_region"] = (
                            None if _ecs_has_unknown(unknown.get("region"))
                            else _ecs_region(after or {}, resource_region)
                        )
                        cost_change.region = (
                            cost_change.meta["after_ecs_region"]
                            if after is not None
                            else cost_change.meta["before_ecs_region"]
                        )
                        if _ecs_has_unknown(unknown.get("desired_count")):
                            cost_change.meta["after_ecs_desired_count"] = None
                        if _ecs_has_unknown(unknown.get("task_definition")):
                            cost_change.meta["after_ecs_task_definition"] = None
                        if (
                            _ecs_has_unknown(unknown.get("launch_type"))
                            or _ecs_has_unknown(unknown.get("capacity_provider_strategy"))
                        ):
                            cost_change.meta["after_ecs_launch_type"] = None
                        for side in ("before", "after"):
                            region = cost_change.meta[f"{side}_ecs_region"]
                            arn = cost_change.meta[f"{side}_ecs_task_definition"]
                            match = None
                            if not cost_change.meta[f"{side}_exists"]:
                                status = "resource-absent"
                            elif not isinstance(arn, str) or not arn:
                                status = "unknown-task-arn"
                            elif not isinstance(region, str) or not region:
                                status = "unknown-region"
                            else:
                                matches = ecs_tasks[side].get((region, arn), [])
                                unknown_region = ecs_tasks[side].get((None, arn), [])
                                if len(matches) > 1 or (matches and unknown_region):
                                    status = "ambiguous"
                                elif unknown_region:
                                    status = "unknown-task-region"
                                elif not matches:
                                    status = "task-not-in-plan"
                                else:
                                    match = matches[0]
                                    status = (
                                        "matched"
                                        if all(match[field] is not None for field in (
                                            "cpu_units", "memory_mib", "architecture"
                                        ))
                                        else "matched-incomplete-task-values"
                                    )
                            cost_change.meta[f"{side}_ecs_task_match"] = match
                            cost_change.meta[f"{side}_ecs_task_match_status"] = status
                    findings.append(cost_change)
                if resource_type == "aws_instance":
                    inline_findings = self._inline_ebs_cost_changes(
                        plan_location, address, actions, before, after
                    )
                    for inline_finding in inline_findings:
                        inline_finding.region = resource_region
                    findings.extend(inline_findings)

        return findings

    @staticmethod
    def _aurora_cluster_tiers(
        changes: list, resource_expressions: dict[str, dict],
    ) -> dict[str, dict[str, tuple[str | None, Any]]]:
        """Storage tier and engine of every Aurora cluster in the plan, by side and full address.

        Unknown or sensitive arguments make the tier unknown; a documented default applies only when
        the configuration provably omits the argument."""
        clusters: dict[str, dict[str, tuple[str | None, Any]]] = {"before": {}, "after": {}}
        for change in changes:
            if (
                not isinstance(change, dict) or change.get("mode") != "managed"
                or change.get("type") != "aws_rds_cluster" or not isinstance(change.get("address"), str)
                or not isinstance(change.get("change"), dict)
            ):
                continue
            change_data, address = change["change"], change["address"]
            expressions = _expressions_for(resource_expressions, address)
            configured = frozenset(expressions) if expressions is not None else None
            for side in ("before", "after"):
                values = change_data.get(side)
                if not isinstance(values, dict):
                    continue
                values = {name: values.get(name) for name in _AURORA_CLUSTER_FIELDS}
                for name in ("engine", "storage_type"):
                    if _mask_state(change_data, side, name):
                        values[name] = None
                for name in _AURORA_CLUSTER_FIELDS[2:]:
                    if _mask_state(change_data, side, name) and (configured is None or name in configured):
                        values[name] = _UNKNOWN_VALUE
                if side == "after":
                    values = apply_defaults("aws_rds_cluster", values, configured)
                tier, _reason = cluster_storage_tier(values)
                clusters[side][address] = (tier, values.get("engine"))
        return clusters

    @staticmethod
    def _aurora_instance_tiers(
        address: str, expressions: dict | None, clusters: dict[str, dict[str, tuple[str | None, Any]]],
    ) -> tuple[tuple[str | None, Any], tuple[str | None, Any]]:
        """(tier, engine) of the cluster an Aurora instance points to, before and after; tier None when unknown.

        The cluster is found through the configuration reference in cluster_identifier, because its
        value is unknown in a plan that creates the cluster."""
        reference = expressions.get("cluster_identifier") if isinstance(expressions, dict) else None
        references = reference.get("references") if isinstance(reference, dict) else None
        found = {
            (match.group("name"), match.group("index"))
            for item in references or ()
            if isinstance(item, str) and (match := CLUSTER_REFERENCE.fullmatch(item)) is not None
            and not item.endswith((".id", ".cluster_identifier"))
        }
        # Terraform lists aws_rds_cluster.x[0] and aws_rds_cluster.x for one reference; keep the specific one.
        found = {item for item in found if item[1] is not None or not any(o[0] == item[0] and o[1] for o in found)}
        if len(found) != 1:
            return (None, None), (None, None)
        name, index = next(iter(found))
        prefix = address.rsplit("aws_rds_cluster_instance.", 1)[0]
        target = f"{prefix}aws_rds_cluster.{name}"
        result: list[tuple[str | None, Any]] = []
        for side in ("before", "after"):
            candidates = [
                value for cluster_address, value in clusters[side].items()
                if (cluster_address == target + index if index else _TRAILING_INDEX.sub("", cluster_address) == target)
            ]
            result.append(candidates[0] if len(set(candidates)) == 1 else (None, None))
        return result[0], result[1]

    @classmethod
    def _inline_ebs_cost_changes(
        cls,
        file: str,
        address: str,
        actions: list,
        before: dict | None,
        after: dict | None,
    ) -> list[Finding]:
        findings: list[Finding] = []
        for block_type in ("root_block_device", "ebs_block_device"):
            before_blocks = cls._block_devices(before, block_type)
            after_blocks = cls._block_devices(after, block_type)
            for index in range(max(len(before_blocks), len(after_blocks))):
                old_block = before_blocks[index] if index < len(before_blocks) else None
                new_block = after_blocks[index] if index < len(after_blocks) else None
                old_price = cls._ebs_price_values(old_block)
                new_price = cls._ebs_price_values(new_block)
                if old_price == new_price:
                    continue
                finding = cls._cost_change_finding(
                    file,
                    "aws_ebs_volume",
                    f"{address}.{block_type}[{index}]",
                    actions,
                    old_price,
                    new_price,
                )
                if finding is not None:
                    finding.meta["source_resource_type"] = "aws_instance"
                    finding.meta["pricing_component"] = block_type
                    findings.append(finding)
        return findings

    @staticmethod
    def _block_devices(resource: dict | None, key: str) -> list[dict]:
        if resource is None:
            return []
        blocks = resource.get(key)
        if isinstance(blocks, dict):
            blocks = [blocks]
        if not isinstance(blocks, list):
            return []
        return [block for block in blocks if isinstance(block, dict)]

    @classmethod
    def _address_region_map(cls, plan: dict) -> dict[str, str]:
        configuration = plan.get("configuration")
        if not isinstance(configuration, dict):
            return {}

        provider_configs = configuration.get("provider_config")
        provider_regions: dict[str, str] = {}
        if isinstance(provider_configs, dict):
            for provider_key, provider in provider_configs.items():
                if not isinstance(provider, dict):
                    continue
                expressions = provider.get("expressions")
                if not isinstance(expressions, dict):
                    continue
                region_expression = expressions.get("region")
                if not isinstance(region_expression, dict):
                    continue
                region = region_expression.get("constant_value")
                if isinstance(region, str) and region.strip():
                    provider_regions[str(provider_key)] = region.strip()

        address_regions: dict[str, str] = {}

        def visit_module(module: dict) -> None:
            if not isinstance(module, dict):
                return
            resources = module.get("resources")
            if isinstance(resources, list):
                for resource in resources:
                    if not isinstance(resource, dict):
                        continue
                    address = resource.get("address")
                    provider_key = resource.get("provider_config_key")
                    if not isinstance(address, str) or not isinstance(provider_key, str):
                        continue
                    region = provider_regions.get(provider_key)
                    if region:
                        address_regions[address] = region
            child_modules = module.get("child_modules")
            if isinstance(child_modules, list):
                for child in child_modules:
                    visit_module(child)

        visit_module(configuration.get("root_module"))
        return address_regions

    @staticmethod
    def _scenario_provider_regions(plan: dict) -> dict[str, str | None]:
        configuration = plan.get("configuration")
        if not isinstance(configuration, dict):
            return {}
        providers = configuration.get("provider_config")
        providers = providers if isinstance(providers, dict) else {}
        result: dict[str, str | None] = {}

        def visit(module: dict, prefix: str = "") -> None:
            resources = module.get("resources", [])
            if isinstance(resources, list):
                for resource in resources:
                    if not isinstance(resource, dict):
                        continue
                    address, provider_key = resource.get("address"), resource.get("provider_config_key")
                    if not isinstance(address, str) or not isinstance(provider_key, str):
                        continue
                    full_address = f"{prefix}.{address}" if prefix else address
                    provider = providers.get(provider_key)
                    if not isinstance(provider, dict):
                        result[full_address] = None
                        continue
                    expressions = provider.get("expressions")
                    if not isinstance(expressions, dict) or "region" not in expressions:
                        continue
                    region = expressions["region"]
                    value = region.get("constant_value") if isinstance(region, dict) else None
                    result[full_address] = (
                        value if isinstance(value, str) and re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+", value)
                        else None
                    )
            calls = module.get("module_calls", {})
            if isinstance(calls, dict):
                for name, call in calls.items():
                    if isinstance(call, dict) and isinstance(call.get("module"), dict):
                        child = f"{prefix}.module.{name}" if prefix else f"module.{name}"
                        visit(call["module"], child)

        root = configuration.get("root_module")
        if isinstance(root, dict):
            visit(root)
        return result

    @staticmethod
    def _resource_configuration_expressions(plan: dict) -> dict[str, dict]:
        configuration = plan.get("configuration")
        if not isinstance(configuration, dict):
            return {}

        expressions_by_address: dict[str, dict] = {}

        def visit_module(module: dict, address_prefix: str = "") -> None:
            resources = module.get("resources")
            if isinstance(resources, list):
                for resource in resources:
                    if not isinstance(resource, dict):
                        continue
                    address = resource.get("address")
                    expressions = resource.get("expressions")
                    if isinstance(address, str) and isinstance(expressions, dict):
                        full_address = (
                            f"{address_prefix}.{address}"
                            if address_prefix
                            else address
                        )
                        expressions_by_address[full_address] = expressions

            module_calls = module.get("module_calls")
            if isinstance(module_calls, dict):
                for module_name, call in module_calls.items():
                    if not isinstance(call, dict):
                        continue
                    child_module = call.get("module")
                    if isinstance(child_module, dict):
                        child_prefix = (
                            f"{address_prefix}.module.{module_name}"
                            if address_prefix
                            else f"module.{module_name}"
                        )
                        visit_module(child_module, child_prefix)

        root_module = configuration.get("root_module")
        if isinstance(root_module, dict):
            visit_module(root_module)
        return expressions_by_address

    @staticmethod
    def _ebs_price_values(block: dict | None) -> dict | None:
        if block is None:
            return None
        return {
            "type": block.get("type", block.get("volume_type")),
            "size": block.get("size", block.get("volume_size")),
            "iops": block.get("iops"),
            "throughput": block.get("throughput"),
        }

    @classmethod
    def _expand_plan_files(cls, inputs: list[Path]) -> list[Path]:
        discovered: set[Path] = set()
        for input_path in inputs:
            if input_path.is_file():
                discovered.add(input_path.resolve())
                continue
            if not input_path.is_dir():
                raise ValueError(f"Plan input is not a readable file or directory: '{input_path}'")
            for pattern in cls.PLAN_JSON_PATTERNS:
                for candidate in input_path.rglob(pattern):
                    if any(part in cls.GENERATED_DIRECTORIES for part in candidate.parts):
                        continue
                    discovered.add(candidate.resolve())
        return sorted(discovered)

    @staticmethod
    def _resource_evidence(
        address: str, resource_type: str, values: dict, actions: list
    ) -> str:
        if resource_type == "aws_s3_bucket":
            lifecycle = (
                "inline lifecycle rule present"
                if values.get("lifecycle_rule")
                else "no inline lifecycle rule"
            )
            return f"{address}; actions={','.join(actions)}; {lifecycle}"
        evidence_keys = {
            "aws_instance": ("instance_type",),
            "aws_db_instance": (
                "instance_class",
                "engine",
                "multi_az",
                "storage_type",
            ),
            "aws_lambda_function": ("architectures",),
            "aws_ebs_volume": ("type", "volume_type", "size"),
            "aws_nat_gateway": ("connectivity_type",),
            "aws_eip": ("domain", "customer_owned_ipv4_pool", "public_ipv4_pool"),
            "aws_elasticache_replication_group": (
                "node_type",
                "engine",
            ),
            "aws_ecs_task_definition": (
                "cpu",
                "memory",
                "runtime_platform",
            ),
            "aws_ecs_service": (
                "desired_count",
                "launch_type",
                "task_definition",
            ),
            "aws_cloudwatch_metric_alarm": ("period",),
            "aws_rds_cluster_instance": ("instance_class", "engine"),
            "aws_vpc_endpoint": ("vpc_endpoint_type",),
        }.get(resource_type, ())
        evidence = [
            f"{key}={values[key]}"
            for key in evidence_keys
            if key in values and values[key] is not None
        ]
        if resource_type == "aws_elasticache_replication_group":
            node_count, _ = _elasticache_node_count(values)
            if node_count is not None:
                evidence.append(f"cache_node_count={node_count}")
        details = ", ".join(evidence) if evidence else "no supported pricing attributes"
        return f"{address}; actions={','.join(actions)}; planned values: {details}"

    @staticmethod
    def _cost_change_finding(
        file: str,
        resource_type: str,
        address: str,
        actions: list,
        before: dict | None,
        after: dict | None,
    ) -> Finding | None:
        before_exists = before is not None
        after_exists = after is not None
        before_values = before or {}
        after_values = after or {}

        if resource_type == "aws_instance":
            before_type = before_values.get("instance_type")
            after_type = after_values.get("instance_type")
            changed = before_type != after_type or before_exists != after_exists
            engine_before = engine_after = None
            multi_az_before = multi_az_after = False
            before_size = after_size = None
            before_iops = after_iops = None
            before_throughput = after_throughput = None
        elif resource_type == "aws_db_instance":
            before_type = before_values.get("instance_class")
            after_type = after_values.get("instance_class")
            engine_before = before_values.get("engine")
            engine_after = after_values.get("engine")
            multi_az_before = _known_bool(before_values.get("multi_az"))
            multi_az_after = _known_bool(after_values.get("multi_az"))
            changed = (
                before_type != after_type
                or engine_before != engine_after
                or multi_az_before != multi_az_after
                or before_exists != after_exists
            )
            before_size = after_size = None
            before_iops = after_iops = None
            before_throughput = after_throughput = None
        elif resource_type == "aws_redshift_cluster":
            before_type = before_values.get("node_type")
            after_type = after_values.get("node_type")
            before_size = _redshift_node_count(before_values)
            after_size = _redshift_node_count(after_values)
            engine_before = engine_after = None
            multi_az_before = _known_bool(before_values.get("multi_az"))
            multi_az_after = _known_bool(after_values.get("multi_az"))
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            fields = ("node_type", "cluster_type", "number_of_nodes", "multi_az")
            changed = (
                any(before_values.get(key) != after_values.get(key) for key in fields)
                or before_exists != after_exists
                or after_values.get("_redshift_pricing_unknown") is True
            )
        elif resource_type == "aws_opensearch_domain":
            before_type, before_size = _opensearch_data_nodes(before_values)
            after_type, after_size = _opensearch_data_nodes(after_values)
            before_roles = _opensearch_node_roles(before_values)
            after_roles = _opensearch_node_roles(after_values)
            engine_before = engine_after = None
            multi_az_before = multi_az_after = None
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            changed = (
                before_type != after_type or before_size != after_size
                or before_roles != after_roles
                or before_exists != after_exists
                or after_values.get("_opensearch_pricing_unknown") is True
            )
        elif resource_type == "aws_ebs_volume":
            before_type = before_values.get("type")
            after_type = after_values.get("type")
            engine_before = engine_after = None
            multi_az_before = multi_az_after = None
            before_size = before_values.get("size")
            after_size = after_values.get("size")
            before_iops = before_values.get("iops")
            after_iops = after_values.get("iops")
            before_throughput = before_values.get("throughput")
            after_throughput = after_values.get("throughput")
            changed = (
                before_type != after_type
                or before_size != after_size
                or before_iops != after_iops
                or before_throughput != after_throughput
                or before_exists != after_exists
            )
        elif resource_type == "aws_nat_gateway":
            before_type = "NAT Gateway" if before_exists else None
            after_type = "NAT Gateway" if after_exists else None
            engine_before = engine_after = None
            multi_az_before = multi_az_after = None
            before_size = after_size = None
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            changed = (
                before_exists != after_exists
                or before_values.get("availability_mode", "zonal") != after_values.get("availability_mode", "zonal")
                or before_values.get("connectivity_type", "public") != after_values.get("connectivity_type", "public")
            )
        elif resource_type == "aws_lb":
            before_type = before_values.get("load_balancer_type")
            after_type = after_values.get("load_balancer_type")
            engine_before = engine_after = None
            multi_az_before = multi_az_after = None
            before_size = after_size = None
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            changed = before_type != after_type or before_exists != after_exists
        elif resource_type == "aws_eip":
            before_type = "Public IPv4 address" if before_exists else None
            after_type = "Public IPv4 address" if after_exists else None
            before_pool = before_values.get("public_ipv4_pool")
            after_pool = after_values.get("public_ipv4_pool")
            before_owned_pool = before_values.get("customer_owned_ipv4_pool")
            after_owned_pool = after_values.get("customer_owned_ipv4_pool")
            engine_before = engine_after = None
            multi_az_before = multi_az_after = None
            before_size = after_size = None
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            changed = (
                before_exists != after_exists
                or before_pool != after_pool
                or before_owned_pool != after_owned_pool
            )
        elif resource_type == "aws_elasticache_replication_group":
            before_type = before_values.get("node_type")
            after_type = after_values.get("node_type")
            engine_before = before_values.get("engine")
            engine_after = after_values.get("engine")
            before_size, before_cluster_mode = _elasticache_node_count(before_values)
            after_size, after_cluster_mode = _elasticache_node_count(after_values)
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            multi_az_before = multi_az_after = None
            changed = (
                before_type != after_type
                or engine_before != engine_after
                or before_size != after_size
                or before_cluster_mode != after_cluster_mode
                or before_exists != after_exists
            )
        elif resource_type in _FIXED_FEE_PLAN_LABELS:
            label = _FIXED_FEE_PLAN_LABELS[resource_type]
            before_type = label if before_exists else None
            after_type = label if after_exists else None
            before_fixed_fee = _fixed_fee_values(resource_type, before_values)
            after_fixed_fee = _fixed_fee_values(resource_type, after_values)
            engine_before = engine_after = None
            multi_az_before = multi_az_after = None
            before_size = after_size = None
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            changed = before_exists != after_exists or before_fixed_fee != after_fixed_fee
        elif resource_type == "aws_rds_cluster_instance":
            before_type = before_values.get("instance_class")
            after_type = after_values.get("instance_class")
            engine_before = before_values.get("engine")
            engine_after = after_values.get("engine")
            before_tier = before_values.get("_aurora_tier")
            after_tier = after_values.get("_aurora_tier")
            multi_az_before = multi_az_after = None
            before_size = after_size = None
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            changed = (
                before_type != after_type or engine_before != engine_after
                or before_tier != after_tier or before_exists != after_exists
            )
        elif resource_type == "aws_ecs_task_definition":
            before_cpu = _ecs_cpu_units(before_values.get("cpu"))
            after_cpu = _ecs_cpu_units(after_values.get("cpu"))
            before_memory = _ecs_memory_mib(before_values.get("memory"))
            after_memory = _ecs_memory_mib(after_values.get("memory"))
            before_arch = _ecs_architecture(before_values.get("runtime_platform"))
            after_arch = _ecs_architecture(after_values.get("runtime_platform"))
            before_type = f"{before_cpu or 'unknown'} CPU"
            after_type = f"{after_cpu or 'unknown'} CPU"
            engine_before = engine_after = None
            multi_az_before = multi_az_after = None
            before_size = before_memory
            after_size = after_memory
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            changed = (
                before_cpu != after_cpu
                or before_memory != after_memory
                or before_arch != after_arch
                or before_exists != after_exists
            )
        elif resource_type == "aws_ecs_service":
            before_count = _ecs_desired_count(before_values.get("desired_count"))
            after_count = _ecs_desired_count(after_values.get("desired_count"))
            before_task = before_values.get("task_definition")
            after_task = after_values.get("task_definition")
            before_launch = _ecs_launch_type(before_values)
            after_launch = _ecs_launch_type(after_values)
            before_type = f"{before_count or 'unknown'} tasks"
            after_type = f"{after_count or 'unknown'} tasks"
            engine_before = before_launch
            engine_after = after_launch
            multi_az_before = multi_az_after = None
            before_size = after_size = None
            before_iops = after_iops = None
            before_throughput = after_throughput = None
            changed = (
                before_count != after_count
                or before_task != after_task
                or before_launch != after_launch
                or before_values.get("region") != after_values.get("region")
                or before_values.get("capacity_provider_strategy") != after_values.get("capacity_provider_strategy")
                or before_exists != after_exists
            )
        else:
            return None

        blocker_fields = _PRICE_BLOCKERS.get(resource_type, ()) + _PRICE_CONTEXT.get(resource_type, ())
        before_blockers = {field: before_values.get(field) for field in blocker_fields}
        after_blockers = {field: after_values.get(field) for field in blocker_fields}
        if blocker_fields and before_blockers != after_blockers:
            changed = True
        if not changed:
            return None

        before_label = str(before_type) if before_type else ("<absent>" if not before_exists else "unknown")
        after_label = str(after_type) if after_type else ("<absent>" if not after_exists else "unknown")
        if resource_type == "aws_db_instance":
            details = (
                f"DB class {before_label} -> {after_label}; "
                f"engine {engine_before or 'unknown'} -> {engine_after or 'unknown'}; "
                f"Multi-AZ {multi_az_before} -> {multi_az_after}"
            )
        elif resource_type == "aws_ebs_volume":
            details = (
                f"EBS {before_label} {before_size or 'unknown'} GiB -> "
                f"{after_label} {after_size or 'unknown'} GiB"
            )
        elif resource_type == "aws_nat_gateway":
            details = f"NAT Gateway {before_label} -> {after_label}"
        elif resource_type == "aws_lb":
            details = f"load balancer type {before_label} -> {after_label}"
        elif resource_type == "aws_eip":
            details = f"Public IPv4 address {before_label} -> {after_label}"
        elif resource_type in _FIXED_FEE_PLAN_LABELS:
            details = f"{_FIXED_FEE_PLAN_LABELS[resource_type]} {before_label} -> {after_label}"
        elif resource_type == "aws_rds_cluster_instance":
            details = (
                f"Aurora {engine_before or engine_after or 'unknown'} instance {before_label} -> {after_label}; "
                f"storage tier {before_tier or 'unknown'} -> {after_tier or 'unknown'}"
            )
        elif resource_type == "aws_elasticache_replication_group":
            details = (
                f"ElastiCache {engine_before or 'unknown'} nodes "
                f"{before_label} x {before_size or 'unknown'} -> "
                f"{after_label} x {after_size or 'unknown'}"
            )
        elif resource_type == "aws_redshift_cluster":
            details = (
                f"Redshift nodes {before_label} x {before_size or 'unknown'} -> "
                f"{after_label} x {after_size or 'unknown'}"
            )
        elif resource_type == "aws_opensearch_domain":
            details = (
                f"OpenSearch data nodes {before_label} x {before_size or 'unknown'} -> "
                f"{after_label} x {after_size or 'unknown'}"
            )
        elif resource_type == "aws_ecs_task_definition":
            details = (
                f"ECS Fargate task {_ecs_details(before_values)} -> "
                f"{_ecs_details(after_values)}"
            )
        elif resource_type == "aws_ecs_service":
            details = (
                f"ECS {engine_before or 'unknown'} service "
                f"{before_count or 'unknown'} -> "
                f"{after_count or 'unknown'} tasks"
            )
        else:
            details = f"instance type {before_label} -> {after_label}"
        meta = {
            "plan_change": True,
            "plan_address": address,
            "plan_actions": actions,
            "before_blockers": before_blockers if before_exists else None,
            "after_blockers": after_blockers if after_exists else None,
            "before_instance_type": before_type,
            "after_instance_type": after_type,
            "before_exists": before_exists,
            "after_exists": after_exists,
            "before_lb_type": before_type if resource_type == "aws_lb" else None,
            "after_lb_type": after_type if resource_type == "aws_lb" else None,
            "engine_before": engine_before,
            "engine_after": engine_after,
            "multi_az_before": multi_az_before,
            "multi_az_after": multi_az_after,
            "before_volume_type": before_type if resource_type == "aws_ebs_volume" else None,
            "after_volume_type": after_type if resource_type == "aws_ebs_volume" else None,
            "before_size_gib": before_size,
            "after_size_gib": after_size,
            "before_iops": before_iops,
            "after_iops": after_iops,
            "before_throughput": before_throughput,
            "after_throughput": after_throughput,
            "before_cache_node_type": (
                before_type
                if resource_type == "aws_elasticache_replication_group"
                else None
            ),
            "after_cache_node_type": (
                after_type
                if resource_type == "aws_elasticache_replication_group"
                else None
            ),
            "before_cache_node_count": (
                before_size
                if resource_type == "aws_elasticache_replication_group"
                else None
            ),
            "after_cache_node_count": (
                after_size
                if resource_type == "aws_elasticache_replication_group"
                else None
            ),
            "before_cluster_mode_enabled": (
                before_cluster_mode
                if resource_type == "aws_elasticache_replication_group"
                else None
            ),
            "after_cluster_mode_enabled": (
                after_cluster_mode
                if resource_type == "aws_elasticache_replication_group"
                else None
            ),
            "before_ecs_cpu_units": (
                _ecs_cpu_units(before_values.get("cpu"))
                if resource_type == "aws_ecs_task_definition"
                else None
            ),
            "after_ecs_cpu_units": (
                _ecs_cpu_units(after_values.get("cpu"))
                if resource_type == "aws_ecs_task_definition"
                else None
            ),
            "before_ecs_memory_mib": (
                _ecs_memory_mib(before_values.get("memory"))
                if resource_type == "aws_ecs_task_definition"
                else None
            ),
            "after_ecs_memory_mib": (
                _ecs_memory_mib(after_values.get("memory"))
                if resource_type == "aws_ecs_task_definition"
                else None
            ),
            "before_ecs_architecture": (
                _ecs_architecture(before_values.get("runtime_platform"))
                if resource_type == "aws_ecs_task_definition"
                else None
            ),
            "after_ecs_architecture": (
                _ecs_architecture(after_values.get("runtime_platform"))
                if resource_type == "aws_ecs_task_definition"
                else None
            ),
            "before_ecs_desired_count": (
                before_count
                if resource_type == "aws_ecs_service"
                else None
            ),
            "after_ecs_desired_count": (
                after_count
                if resource_type == "aws_ecs_service"
                else None
            ),
            "before_ecs_launch_type": (
                engine_before
                if resource_type == "aws_ecs_service"
                else None
            ),
            "after_ecs_launch_type": (
                engine_after
                if resource_type == "aws_ecs_service"
                else None
            ),
            "before_ecs_task_definition": (
                before_task
                if resource_type == "aws_ecs_service"
                else None
            ),
            "after_ecs_task_definition": (
                after_task
                if resource_type == "aws_ecs_service"
                else None
            ),
            "before_public_ipv4_pool": (
                before_values.get("public_ipv4_pool")
                if resource_type == "aws_eip"
                else None
            ),
            "after_public_ipv4_pool": (
                after_values.get("public_ipv4_pool")
                if resource_type == "aws_eip"
                else None
            ),
            "before_customer_owned_ipv4_pool": (
                before_values.get("customer_owned_ipv4_pool")
                if resource_type == "aws_eip"
                else None
            ),
            "after_customer_owned_ipv4_pool": (
                after_values.get("customer_owned_ipv4_pool")
                if resource_type == "aws_eip"
                else None
            ),
        }
        if resource_type == "aws_nat_gateway":
            fields = {"connectivity_type": "public", "availability_mode": "zonal"}
            meta["before_nat_values"] = {key: before_values.get(key, default) for key, default in fields.items()}
            meta["after_nat_values"] = {key: after_values.get(key, default) for key, default in fields.items()}
        elif resource_type == "aws_redshift_cluster":
            fields = ("node_type", "cluster_type", "number_of_nodes", "multi_az")
            meta["before_redshift_values"] = {key: before_values.get(key) for key in fields}
            meta["after_redshift_values"] = {key: after_values.get(key) for key in fields}
        elif resource_type == "aws_rds_cluster_instance":
            meta["before_aurora_tier"] = before_tier
            meta["after_aurora_tier"] = after_tier
        elif resource_type in _FIXED_FEE_PLAN_LABELS:
            meta["before_fixed_fee_values"] = before_fixed_fee
            meta["after_fixed_fee_values"] = after_fixed_fee
        elif resource_type == "aws_opensearch_domain":
            meta["before_opensearch_config"] = {"instance_type": before_type, "instance_count": before_size}
            meta["after_opensearch_config"] = {"instance_type": after_type, "instance_count": after_size}
            meta["before_opensearch_roles"] = before_roles
            meta["after_opensearch_roles"] = after_roles
        evidence = f"{address}; actions={','.join(actions)}; {details}"
        if resource_type == "aws_ebs_volume":
            cost_scope = "EBS storage component only"
            assumptions = [
                "EBS gp2/gp3 storage pricing; size is in GiB and billed per GB-month.",
                "gp3 estimate requires known IOPS and throughput at or below included baselines.",
                "Snapshot, provisioned IOPS, throughput add-ons, taxes, and discounts are excluded.",
            ]
        elif resource_type == "aws_nat_gateway":
            cost_scope = "fixed hourly component only"
            assumptions = [
                "Assumes 730 running hours per month.",
                "NAT data processing, cross-AZ transfer, taxes, and discounts are excluded; public IPv4 addresses are priced separately when represented in the plan.",
            ]
        elif resource_type == "aws_lb":
            cost_scope = "regional ALB/NLB fixed hourly component only"
            assumptions = [
                "Assumes a regional load balancer running 730 hours per month; Outposts pricing is not included.",
                "Capacity units, data transfer, taxes, discounts, and deployment overlap are excluded.",
            ]
        elif resource_type == "aws_eip":
            cost_scope = "one AWS-owned public IPv4 address only"
            assumptions = [
                "Assumes 730 address-hours per month.",
                "Uses the regional AWS Price List rate for in-use or idle public IPv4 addresses.",
                "Customer-owned IPv4 addresses are not charged; custom address pools without a matching catalog rate remain unknown.",
            ]
        elif resource_type == "aws_elasticache_replication_group":
            cost_scope = "known cache node-hours only"
            assumptions = [
                "Assumes 730 running hours per month for each planned cache node.",
                "Cluster mode uses its planned shard and replica count; unknown node counts are not estimated.",
                "Backups, data transfer, taxes, and discounts are excluded.",
            ]
        elif resource_type == "aws_redshift_cluster":
            cost_scope = "single-AZ provisioned compute node-hours only"
            assumptions = [
                "Assumes 730 running hours per month per On-Demand compute node.",
                "Multi-AZ and unknown cluster configurations are not priced.",
                "Managed storage, snapshots, concurrency scaling, taxes, and discounts are excluded.",
            ]
        elif resource_type == "aws_opensearch_domain":
            cost_scope = "OpenSearch data-node hours only"
            assumptions = [
                "Assumes 730 running hours per month per On-Demand data node.",
                "Dedicated main, warm and coordinator nodes, storage, extended support, taxes, and discounts are excluded.",
            ]
        elif resource_type == "aws_rds_cluster_instance":
            cost_scope = "Aurora provisioned instance hours only"
            assumptions = [
                "Assumes 730 running hours per month at the Aurora Standard or I/O-Optimized instance rate of the cluster.",
                "The cluster must be in the same plan and its storage type known; otherwise the price is unknown.",
                "Storage, I/O, backups, Serverless v2 capacity, taxes, and discounts are excluded.",
            ]
        elif resource_type in _FIXED_FEE_PLAN_SCOPES:
            cost_scope, assumptions = _FIXED_FEE_PLAN_SCOPES[resource_type]
            assumptions = list(assumptions)
        elif resource_type == "aws_ecs_task_definition":
            cost_scope = "one Linux Fargate task's CPU and memory only"
            assumptions = [
                "Assumes 730 running hours per month for one task.",
                "Task desired count, service uptime, autoscaling, ephemeral storage, and Windows licensing are excluded.",
                "x86 and ARM CPU/memory rates differ; unsupported OS families are left unknown.",
            ]
        elif resource_type == "aws_ecs_service":
            cost_scope = "known Fargate service desired task count only"
            assumptions = [
                "Fargate task CPU/memory must be resolvable from a task definition in the plan.",
                "Assumes 730 running hours per month for every desired task.",
                "Autoscaling, task stops, deployment overlap, ephemeral storage, and Windows licensing are excluded.",
            ]
        else:
            cost_scope = "instance compute only"
            assumptions = [
                "On-Demand instance pricing; actual purchase options and discounts may differ.",
                "730 hours per month; storage, networking, and usage-based charges are excluded.",
            ]
        return Finding(
            category=Category.COST_CHANGE,
            severity=Severity.INFO,
            title=f"Planned price change for '{address}'",
            description=(
                f"The plan changes {details}. Price comparison covers the {cost_scope}; "
                "unavailable prices are left blank."
            ),
            file=file,
            resource_type=resource_type,
            resource_name=address,
            recommendation=(
                "Compare this plan's price delta with workload requirements; the estimate "
                "does not include storage, networking, discounts, or utilization."
            ),
            evidence=evidence,
            assumptions=assumptions,
            meta=meta,
        )


def _known_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    return None


_SEARCH_TYPE = re.compile(r"[a-z0-9]+\.[a-z0-9]+\.search")


def _opensearch_data_nodes(values: dict) -> tuple[str | None, int | None]:
    block = _scalar(values.get("cluster_config"))
    if not isinstance(block, dict):
        return None, None
    node_type = _scalar(block.get("instance_type"))
    count = _scalar(block.get("instance_count"))
    if not isinstance(node_type, str) or not _SEARCH_TYPE.fullmatch(node_type) or _whole_number(count, 1) is None:
        return None, None
    return node_type, int(count)


def _opensearch_node_roles(values: dict) -> list[tuple[str, int]] | None:
    """(instance type, count) for every billed node role, or None when a role cannot be priced.

    Data nodes and dedicated main nodes use the same instance price table. UltraWarm and coordinator
    nodes are separate products, so a configured warm or coordinator role makes the whole domain
    unknown rather than silently dropping those nodes.
    """
    block = _scalar(values.get("cluster_config"))
    if not isinstance(block, dict):
        return None
    data_type, data_count = _opensearch_data_nodes(values)
    if data_type is None or data_count is None:
        return None
    roles = [(data_type, data_count)]
    master_enabled = _scalar(block.get("dedicated_master_enabled"))
    if master_enabled is True:
        master_type = _scalar(block.get("dedicated_master_type"))
        master_count = _whole_number(_scalar(block.get("dedicated_master_count")), 1)
        if not isinstance(master_type, str) or not _SEARCH_TYPE.fullmatch(master_type) or master_count is None:
            return None
        roles.append((master_type, master_count))
    elif master_enabled not in (None, False):
        return None
    warm = _scalar(block.get("warm_enabled"))
    if warm not in (None, False):
        return None
    coordinator = _scalar(block.get("node_options"))
    if coordinator not in (None, [], {}) and coordinator != "":
        return None
    return roles


def _whole_number(value: Any, minimum: int) -> int | None:
    """A literal whole number at or above ``minimum``; booleans, floats with a fraction and strings are not."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != int(value) or int(value) < minimum:
        return None
    return int(value)


def _redshift_node_count(values: dict) -> int | None:
    """Compute nodes of a provisioned cluster, following the provider.

    The provider sends multi-node only when ``number_of_nodes`` is above 1 and single-node otherwise
    (``cluster_type`` is derived, not an input), so the node count alone decides the price. A
    declared ``cluster_type`` that contradicts the count is unknown rather than guessed.
    """
    if values.get("multi_az") is not False:
        return None
    count = _whole_number(values.get("number_of_nodes"), 1)
    if count is None:
        return None
    cluster_type = values.get("cluster_type")
    if cluster_type is not None and cluster_type != ("multi-node" if count > 1 else "single-node"):
        return None
    return count


def _elasticache_node_count(values: dict) -> tuple[int | None, bool]:
    """Nodes of a replication group and whether it is configured with node groups (cluster mode).

    Cluster mode counts ``num_node_groups * (replicas_per_node_group + 1)``; otherwise the count is
    ``num_cache_clusters``. When the arguments disagree, or per-shard ``node_group_configuration``
    blocks make the count depend on them, the count is unknown. The pre-6.0 ``cluster_mode`` block
    shape is still read so older plans keep working.
    """
    legacy = values.get("cluster_mode")
    blocks = [legacy] if isinstance(legacy, dict) else [b for b in legacy if isinstance(b, dict)] if isinstance(legacy, list) else []
    groups_raw = values.get("num_node_groups", blocks[0].get("num_node_groups") if blocks else None)
    replicas_raw = values.get("replicas_per_node_group", blocks[0].get("replicas_per_node_group") if blocks else None)
    groups_set = groups_raw is not None or bool(blocks) or values.get("cluster_mode_enabled") is True
    if values.get("node_group_configuration"):
        return None, True
    clusters = _whole_number(values.get("num_cache_clusters", values.get("number_cache_clusters")), 1)
    if groups_set:
        groups, replicas = _whole_number(groups_raw, 1), _whole_number(replicas_raw, 0)
        if groups is None or replicas is None:
            return None, True
        total = groups * (replicas + 1)
        # A non-null cluster count that disagrees is stale or inconsistent state: do not guess.
        return (total if clusters in (None, total) else None), True
    return clusters, False


def _ecs_cpu_units(raw_value: Any) -> int | None:
    try:
        value = int(_scalar(raw_value))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _ecs_memory_mib(raw_value: Any) -> int | None:
    try:
        value = int(_scalar(raw_value))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _ecs_desired_count(raw_value: Any) -> int | None:
    try:
        value = int(_scalar(raw_value))
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


_INDEX_SEGMENT = re.compile(r'\[(?:[0-9]+|"(?:[^"\\]|\\.)*")\]')
_UNKNOWN_VALUE = "__unknown__"
_AWS_REGION = re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d+")
# Attributes that can change a resource's price but are not modeled. A set or unknown value makes the
# price unknown instead of being ignored.
# Arguments that decide the price. An unknown or sensitive value is masked so it can neither be
# priced nor leak into a report.
_PRICED_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "aws_nat_gateway": ("connectivity_type", "availability_mode"),
    "aws_ebs_volume": ("type", "volume_type", "size", "iops", "throughput"),
    "aws_eip": ("public_ipv4_pool", "customer_owned_ipv4_pool"),
    "aws_lb": ("load_balancer_type",),
    "aws_instance": ("instance_type",),
    "aws_db_instance": ("instance_class", "engine", "multi_az"),
    "aws_elasticache_replication_group": (
        "node_type", "engine", "num_cache_clusters", "num_node_groups", "replicas_per_node_group",
    ),
    "aws_redshift_cluster": ("node_type", "number_of_nodes", "cluster_type", "multi_az"),
    "aws_cloudwatch_metric_alarm": ("metric_name", "period"),
    "aws_vpc_endpoint": ("vpc_endpoint_type", "subnet_ids"),
    "aws_vpn_connection": ("type",),
    "aws_route53_health_check": ("type",),
    "aws_wafv2_web_acl": ("scope",),
    "aws_dynamodb_table": ("billing_mode", "table_class", "read_capacity", "write_capacity"),
    "aws_elasticache_cluster": ("node_type", "engine", "num_cache_nodes"),
    "aws_mq_broker": ("host_instance_type", "engine_type", "deployment_mode"),
    "aws_rds_cluster_instance": ("instance_class", "engine"),
}
_AURORA_CLUSTER_FIELDS = ("engine", "storage_type", *guard_attributes("aws_rds_cluster"))
_TRAILING_INDEX = re.compile(r"\[[^\]]*\]$")

# Fixed-fee resources: label used in the change description and the arguments that decide the price.
_FIXED_FEE_PLAN_LABELS = {
    "aws_kms_key": "KMS customer managed key",
    "aws_secretsmanager_secret": "Secrets Manager secret",
    "aws_cloudwatch_metric_alarm": "CloudWatch metric alarm",
    "aws_cloudwatch_composite_alarm": "CloudWatch composite alarm",
    "aws_cloudwatch_dashboard": "CloudWatch dashboard",
    "aws_route53_zone": "Route 53 hosted zone",
    "aws_route53_health_check": "Route 53 health check",
    "aws_route53profiles_profile": "Route 53 Profile",
    "aws_wafv2_web_acl": "WAFv2 Web ACL",
    "aws_dynamodb_table": "DynamoDB table",
    "aws_elasticache_cluster": "ElastiCache cluster",
    "aws_mq_broker": "Amazon MQ broker",
    "aws_vpc_endpoint": "VPC endpoint",
    "aws_vpn_connection": "Site-to-Site VPN connection",
    "aws_ec2_transit_gateway_vpc_attachment": "Transit Gateway VPC attachment",
}
_FIXED_FEE_PLAN_SCOPES = {
    "aws_kms_key": (
        "one key version's monthly charge only",
        (
            "Prorated hourly; one key version. Rotation adds up to two key-months in later months.",
            "API requests, taxes, and discounts are excluded.",
        ),
    ),
    "aws_secretsmanager_secret": (
        "one secret's monthly storage charge only",
        (
            "Prorated hourly; the 30-day free trial for new secrets is not applied.",
            "API calls, replica secrets, taxes, and discounts are excluded.",
        ),
    ),
    "aws_cloudwatch_metric_alarm": (
        "one single-metric alarm's monthly charge only",
        (
            "Standard or high-resolution rate chosen from the alarm period.",
            "The account-wide alarm free tier is not applied; metric math and anomaly detection alarms are unknown.",
        ),
    ),
    "aws_cloudwatch_composite_alarm": (
        "one composite alarm's monthly charge only",
        (
            "Prorated hourly for the composite alarm itself.",
            "Referenced child alarms, SNS notifications, taxes, and discounts are excluded.",
        ),
    ),
    "aws_cloudwatch_dashboard": (
        "one dashboard's monthly charge only",
        (
            "Billed per dashboard per month; the account-wide 3-dashboard free tier is not applied.",
            "Dashboard API requests, taxes, and discounts are excluded.",
        ),
    ),
    "aws_route53_zone": (
        "one hosted zone's base monthly charge only",
        (
            "Uses the first-25 hosted zones rate; account-wide volume discounts above 25 zones are not applied.",
            "DNS queries, health checks, extra records beyond 10,000, taxes, and discounts are excluded.",
        ),
    ),
    "aws_route53_health_check": (
        "one calculated or CloudWatch health check's monthly charge only",
        (
            "Uses the AWS endpoint basic rate; the account-wide first-50 free tier is not applied.",
            "HTTP/HTTPS/TCP endpoint health checks stay unknown; taxes and discounts are excluded.",
        ),
    ),
    "aws_route53profiles_profile": (
        "Route 53 Profile base package hours only",
        (
            "Assumes 730 hours per month (includes up to 100 VPC associations).",
            "Additional VPC associations beyond 100, taxes, and discounts are excluded.",
        ),
    ),
    "aws_wafv2_web_acl": (
        "one WAFv2 Web ACL's base monthly charge only",
        (
            "Prorated hourly for the Web ACL itself (REGIONAL or CLOUDFRONT scope).",
            "Rules, managed rule groups, requests, CAPTCHA/challenge, Shield Advanced waivers, taxes, and discounts are excluded.",
        ),
    ),
    "aws_dynamodb_table": (
        "provisioned STANDARD RCU/WCU hours only",
        (
            "Assumes 730 hours per month for table read_capacity and write_capacity; the 25 RCU/WCU free tier is not applied.",
            "Storage, backups, streams, GSIs, global table replicas, PAY_PER_REQUEST usage, taxes, and discounts are excluded.",
        ),
    ),
    "aws_elasticache_cluster": (
        "standalone ElastiCache On-Demand node-hours only",
        (
            "Assumes 730 hours per month per node for Redis, Memcached or Valkey.",
            "Backups, data transfer, replication group clusters, Outposts, taxes, and discounts are excluded.",
        ),
    ),
    "aws_mq_broker": (
        "Amazon MQ broker instance hours only",
        (
            "Assumes 730 hours per month for ActiveMQ or RabbitMQ Single-AZ or Multi-AZ brokers.",
            "EFS/EBS storage, data transfer, CRDR replication, taxes, and discounts are excluded.",
        ),
    ),
    "aws_vpc_endpoint": (
        "interface endpoint hours per Availability Zone only",
        (
            "Assumes 730 hours per month for each subnet (Availability Zone) of an interface endpoint.",
            "Data processing, cross-Region transfer, taxes, and discounts are excluded; gateway endpoints have no charge.",
        ),
    ),
    "aws_vpn_connection": (
        "standard ipsec.1 connection hours only",
        (
            "Assumes 730 provisioned hours per month.",
            "Transit Gateway attachments, data transfer, acceleration, tunnel IPv4 addresses, logs, "
            "Secrets Manager storage, taxes, and discounts are excluded.",
        ),
    ),
    "aws_ec2_transit_gateway_vpc_attachment": (
        "Transit Gateway VPC attachment hours only",
        (
            "Assumes 730 provisioned hours per month; one attachment is charged regardless of subnet count.",
            "Data processing, data transfer, taxes, and discounts are excluded.",
        ),
    ),
}


def _fixed_fee_values(resource_type: str, values: dict) -> dict:
    """The arguments that decide a fixed-fee price; subnet IDs are reduced to a count."""
    if resource_type == "aws_cloudwatch_metric_alarm":
        return {"metric_name": values.get("metric_name"), "period": values.get("period")}
    if resource_type == "aws_vpn_connection":
        return {"type": values.get("type")}
    if resource_type == "aws_route53_health_check":
        return {"type": values.get("type")}
    if resource_type == "aws_wafv2_web_acl":
        return {"scope": values.get("scope")}
    if resource_type == "aws_dynamodb_table":
        return {
            "billing_mode": values.get("billing_mode"),
            "table_class": values.get("table_class"),
            "read_capacity": values.get("read_capacity"),
            "write_capacity": values.get("write_capacity"),
        }
    if resource_type == "aws_elasticache_cluster":
        return {
            "node_type": values.get("node_type"),
            "engine": values.get("engine"),
            "num_cache_nodes": values.get("num_cache_nodes"),
        }
    if resource_type == "aws_mq_broker":
        return {
            "host_instance_type": values.get("host_instance_type"),
            "engine_type": values.get("engine_type"),
            "deployment_mode": values.get("deployment_mode"),
        }
    if resource_type == "aws_vpc_endpoint":
        subnets = values.get("subnet_ids")
        return {
            "vpc_endpoint_type": values.get("vpc_endpoint_type"),
            "subnet_count": len(subnets) if isinstance(subnets, list) else None,
        }
    return {}


def _gateway_endpoints_only(before: dict | None, after: dict | None) -> bool:
    """True when every existing side is a literal Gateway endpoint, which has no charge."""
    sides = [side for side in (before, after) if side is not None]
    return bool(sides) and all(side.get("vpc_endpoint_type") == "Gateway" for side in sides)
# Derived from the shared guard table so the plan and static paths cannot drift apart. The
# availability zone is a context value: a known zone is checked, an unknown zone is not a blocker
# because it is computed from the subnet and is unknown in almost every new plan.
_CONTEXT_ATTRIBUTES = frozenset({"availability_zone"})
_PRICE_BLOCKERS = {
    resource_type: tuple(a for a in guard_attributes(resource_type) if a not in _CONTEXT_ATTRIBUTES)
    for resource_type in GUARDS
}
_PRICE_CONTEXT = {
    resource_type: tuple(a for a in guard_attributes(resource_type) if a in _CONTEXT_ATTRIBUTES)
    for resource_type in GUARDS
}


def _expressions_for(expressions_by_address: dict[str, dict], address: str) -> dict | None:
    """Configuration expressions for a plan address, ignoring count/for_each indexes.

    Returns None when the resource is not in the configuration, so callers can tell
    "attribute not configured" from "configuration unavailable".
    """
    found = expressions_by_address.get(_INDEX_SEGMENT.sub("", address))
    return found if isinstance(found, dict) else None


def _mask_state(change_data: dict, side: str, field: str) -> str | None:
    """Return "unknown" or "sensitive" when Terraform marks this field that way, else None."""
    for state in ("unknown", "sensitive"):
        mask = change_data.get(f"{side}_{state}")
        if mask is True or (isinstance(mask, dict) and _ecs_has_unknown(mask.get(field))):
            return state
    return None


def _ecs_has_unknown(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_ecs_has_unknown(item) for item in value.values())
    if isinstance(value, list):
        return any(_ecs_has_unknown(item) for item in value)
    return value is True


def _ecs_launch_type(values: dict) -> str | None:
    launch_type = values.get("launch_type")
    if not isinstance(launch_type, str) or values.get("capacity_provider_strategy"):
        return None
    return launch_type.upper()


def _ecs_region(values: dict, fallback: str) -> str | None:
    region = values.get("region")
    if region is None:
        return fallback
    return region.strip() if isinstance(region, str) and region.strip() else None


def _ecs_task_metadata(change: dict, fallback_region: str, plan_source_id: str) -> dict:
    before = change.get("before")
    after = change.get("after")
    unknown = change.get("after_unknown")
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    unknown = unknown if isinstance(unknown, dict) else {}
    metadata = {
        "plan_source_id": plan_source_id,
        "before_ecs_region": _ecs_region(before, fallback_region),
        "after_ecs_region": (
            None if _ecs_has_unknown(unknown.get("region"))
            else _ecs_region(after, fallback_region)
        ),
        "before_ecs_arn": before.get("arn"),
        "after_ecs_arn": None if _ecs_has_unknown(unknown.get("arn")) else after.get("arn"),
        "before_ecs_cpu_units": _ecs_cpu_units(before.get("cpu")),
        "after_ecs_cpu_units": (
            None if _ecs_has_unknown(unknown.get("cpu")) else _ecs_cpu_units(after.get("cpu"))
        ),
        "before_ecs_memory_mib": _ecs_memory_mib(before.get("memory")),
        "after_ecs_memory_mib": (
            None if _ecs_has_unknown(unknown.get("memory")) else _ecs_memory_mib(after.get("memory"))
        ),
        "before_ecs_architecture": _ecs_architecture(before.get("runtime_platform")),
        "after_ecs_architecture": (
            None if _ecs_has_unknown(unknown.get("runtime_platform"))
            else _ecs_architecture(after.get("runtime_platform"))
        ),
    }
    if change.get("actions") == ["no-op"]:
        fields = {
            "region": "region", "arn": "arn", "cpu_units": "cpu",
            "memory_mib": "memory", "architecture": "runtime_platform",
        }
        inconsistent = any(
            not _ecs_has_unknown(unknown.get(unknown_field))
            and metadata[f"before_ecs_{field}"] != metadata[f"after_ecs_{field}"]
            for field, unknown_field in fields.items()
        )
        if inconsistent:
            for side in ("before", "after"):
                for field in ("cpu_units", "memory_mib", "architecture"):
                    metadata[f"{side}_ecs_{field}"] = None
    return metadata


def _ecs_architecture(runtime_platform: Any) -> str | None:
    platform = runtime_platform
    if isinstance(platform, list):
        if not platform:
            platform = {}
        elif len(platform) == 1:
            platform = platform[0]
        else:
            return None
    if platform is None:
        return "X86_64"
    if not isinstance(platform, dict):
        return None
    os_family = platform.get("operating_system_family", platform.get("operatingSystemFamily"))
    if os_family is not None and os_family != "LINUX":
        return None
    cpu_architecture = str(
        platform.get("cpu_architecture", platform.get("cpuArchitecture")) or "X86_64"
    ).upper()
    if cpu_architecture in {"ARM64", "X86_64"}:
        return cpu_architecture
    return None


def _ecs_details(values: dict) -> str:
    cpu = _ecs_cpu_units(values.get("cpu"))
    memory = _ecs_memory_mib(values.get("memory"))
    architecture = _ecs_architecture(values.get("runtime_platform"))
    cpu_text = f"{cpu or 'unknown'} units"
    memory_text = f"{memory or 'unknown'} MiB"
    return f"{architecture or 'unknown'} {cpu_text} / {memory_text}"

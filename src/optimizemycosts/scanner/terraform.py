"""Terraform scanner.

Parses ``*.tf`` with python-hcl2 and flags the three cost categories from the
product brief: over-provisioned GPU/CPU instances, unnecessary NAT gateways,
and wrong disk types. Output is purely structural Findings; cost figures are
filled in later by the pricing layer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import hcl2

from optimizemycosts.config import (
    DEFAULT_REGION,
    EXPENSIVE_INSTANCE_FAMILIES,
    NAT_GATEWAY_MONTHLY_BASE_USD,
    OVERSIZED_COMPUTE_FAMILIES,
    SUBOPTIMAL_EBS_TYPES,
)
from optimizemycosts.models import Category, Currency, Finding, Severity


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
            if ".terraform" in tf.parts:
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
            handler = self._HANDLERS.get(rtype)
            if handler is None:
                continue
            findings.extend(handler(self, rtype, rname, attrs, rel))
        return findings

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
                    severity=Severity.HIGH,
                    title=f"GPU/accelerator instance {instance_type} in use",
                    description=(
                        f"{rname} uses {instance_type}. {expensive_note}. "
                        "If this is inference, a local quantized model (Phi-4-mini / "
                        "Llama 4-bit) can remove this cost entirely."
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation=(
                        "Benchmark a local quantized model first; downgrade the "
                        "instance to a CPU family (c7i/m7i) if GPU is not required."
                    ),
                    meta={"instance_type": instance_type, "family": family},
                )
            )
        elif instance_type.lower() in OVERSIZED_COMPUTE_FAMILIES:
            findings.append(
                Finding(
                    category=Category.OVER_PROVISIONING,
                    severity=Severity.MEDIUM,
                    title=f"Likely oversized instance {instance_type}",
                    description=(
                        f"{rname} uses {instance_type}. "
                        f"{OVERSIZED_COMPUTE_FAMILIES[instance_type.lower()]}."
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation="Right-size to a smaller instance or enable autoscaling.",
                    meta={"instance_type": instance_type},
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
                severity=Severity.MEDIUM,
                title=f"NAT Gateway '{rname}' adds recurring cost",
                description=(
                    "Each NAT Gateway costs ~$32/mo plus $0.045/GB processed. "
                    "Multi-AZ NAT or always-on NAT is a common waste source."
                ),
                file=file,
                resource_type=rtype,
                resource_name=rname,
                region=self.region,
                current_monthly_cost=NAT_GATEWAY_MONTHLY_BASE_USD,
                current_currency=Currency.USD,
                recommendation=(
                    "Use a single-AZ NAT, VPC Gateway Endpoints for S3/DynamoDB, "
                    "or scheduled NAT for dev environments."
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
            out.append(
                Finding(
                    category=Category.STORAGE,
                    severity=Severity.MEDIUM,
                    title=f"Suboptimal EBS type '{vol_type}' ({context})",
                    description=(
                        f"{rname} uses {vol_type}. "
                        f"{SUBOPTIMAL_EBS_TYPES[vol_type]}."
                    ),
                    file=file,
                    resource_type=rtype,
                    resource_name=rname,
                    region=self.region,
                    recommendation="Switch to gp3, the modern default, unless low-latency IOPS are required.",
                    meta={"volume_type": vol_type},
                )
            )
        return out

    _HANDLERS = {
        "aws_instance": _handle_instance,
        "aws_nat_gateway": _handle_nat_gateway,
        "aws_ebs_volume": _handle_ebs_volume,
    }

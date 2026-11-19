"""Enrich Findings with live AWS costs.

This is where the headline savings number comes from. Policy is deliberately
aligned with the product pitch:

* GPU / accelerator instances used for inference are replaced by a *local
  quantized model* — optimized cost is 0 (the API/cloud cost disappears).
* Oversized compute instances are right-sized to a CPU baseline.
* NAT gateways are removed in favor of VPC endpoints / scheduled NAT — cost 0.

When AWS credentials are not available we leave costs unset and the report
tells the user to configure a profile; nothing crashes.
"""

from __future__ import annotations

from optimizemycosts.config import EXPENSIVE_INSTANCE_FAMILIES
from optimizemycosts.models import Category, Currency, Finding
from optimizemycosts.pricing.aws import AWSPricing

# Right-size target for oversized *compute* (non-GPU) families.
COMPUTE_RIGHTSIZE_TARGET = "c7i.large"


def enrich_findings(findings: list[Finding], pricing: AWSPricing) -> bool:
    """Fill current/optimized costs in place. Returns whether pricing was used."""
    if not pricing.available():
        return False

    for f in findings:
        instance_type = f.meta.get("instance_type") if f.meta else None

        if f.category == Category.OVER_PROVISIONING and instance_type:
            current = pricing.on_demand_monthly(instance_type)
            f.current_monthly_cost = current
            f.current_currency = Currency.USD
            family = instance_type.split(".")[0].lower()
            if family in EXPENSIVE_INSTANCE_FAMILIES:
                # Local quantized model removes the cloud/API cost entirely.
                f.optimized_monthly_cost = 0.0
            else:
                f.optimized_monthly_cost = (
                    pricing.on_demand_monthly(COMPUTE_RIGHTSIZE_TARGET) or 0.0
                )

        elif f.category == Category.NETWORKING and f.resource_type == "aws_nat_gateway":
            # Scanner already set current_monthly_cost to the NAT base cost.
            if f.current_monthly_cost is None:
                f.current_monthly_cost = 32.40
            f.optimized_monthly_cost = 0.0

    return True

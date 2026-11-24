"""Reference data and defaults used by scanners and pricing.

These tables encode the heuristics from the product brief: which instance
families are considered expensive (GPU/ML), which are right-sized candidates,
which EBS volume types waste money, and the default AWS region.
"""

from __future__ import annotations

# Default AWS region. The brief calls out eu-central-1 (Frankfurt) explicitly.
DEFAULT_REGION = "eu-central-1"

# AWS Pricing service operates from us-east-1 / ap-south-1; queries are global.
PRICING_REGION = "us-east-1"

# GPU / accelerator families that may warrant a utilization review.
EXPENSIVE_INSTANCE_FAMILIES = {
    "g5": "GPU-backed instance; utilization is not available in this scan",
    "g4dn": "GPU-backed instance; utilization is not available in this scan",
    "g6": "GPU-backed instance; utilization is not available in this scan",
    "gr6": "GPU-backed instance; utilization is not available in this scan",
    "p3": "GPU-backed instance; utilization is not available in this scan",
    "p4": "GPU-backed instance; utilization is not available in this scan",
    "p5": "GPU-backed instance; utilization is not available in this scan",
    "p5e": "GPU-backed instance; utilization is not available in this scan",
    "inf2": "Accelerator-backed instance; utilization is not available in this scan",
    "trn1": "Accelerator-backed instance; utilization is not available in this scan",
}

# Compute-heavy families that are commonly over-provisioned for web/worker loads.
OVERSIZED_COMPUTE_FAMILIES = {
    "c7i.4xl": "16 vCPU",
    "c7i.8xl": "32 vCPU",
    "m7i.4xl": "16 vCPU",
    "m7i.8xl": "32 vCPU",
    "r7i.4xl": "16 vCPU / 128 GiB",
}

# Potential Graviton alternatives. Compatibility and price must be verified for
# each workload before recommending a migration.
GRAVITON_UPGRADES = {
    "t2": ("t4g", "A Graviton alternative may be available; verify application compatibility."),
    "t3": ("t4g", "A Graviton alternative may be available; verify application compatibility."),
    "m4": ("m7g", "A Graviton alternative may be available; verify application compatibility."),
    "m5": ("m7g", "A Graviton alternative may be available; verify application compatibility."),
    "c4": ("c7g", "A Graviton alternative may be available; verify application compatibility."),
    "c5": ("c7g", "A Graviton alternative may be available; verify application compatibility."),
    "r4": ("r7g", "A Graviton alternative may be available; verify application compatibility."),
    "r5": ("r7g", "A Graviton alternative may be available; verify application compatibility."),
}

# Potential RDS Graviton alternatives; check engine and version support.
RDS_GRAVITON_UPGRADES = {
    "db.t2": ("db.t4g", "Check engine and version compatibility for a Graviton alternative."),
    "db.t3": ("db.t4g", "Check engine and version compatibility for a Graviton alternative."),
    "db.m4": ("db.m7g", "Check engine and version compatibility for a Graviton alternative."),
    "db.m5": ("db.m7g", "Check engine and version compatibility for a Graviton alternative."),
    "db.r4": ("db.r7g", "Check engine and version compatibility for a Graviton alternative."),
    "db.r5": ("db.r7g", "Check engine and version compatibility for a Graviton alternative."),
}

# RDS oversized instances
OVERSIZED_RDS_CLASSES = {
    "db.m5.4xlarge", "db.m5.8xlarge", "db.m5.16xlarge",
    "db.m6i.4xlarge", "db.m6i.8xlarge", "db.m7i.4xlarge",
    "db.r5.4xlarge", "db.r5.8xlarge", "db.r6i.4xlarge",
}

# EBS volume types whose cost/performance should be checked against workload needs.
SUBOPTIMAL_EBS_TYPES = {
    "gp2": "Legacy SSD; gp3 may be a better fit depending on size, IOPS, and throughput.",
    "io1": "Provisioned IOPS; compare its cost and performance with gp3 for this workload.",
    "io2": "Provisioned IOPS; compare its cost and performance with gp3 for this workload.",
    "st1": "Throughput HDD; verify that this volume type matches the access pattern.",
    "sc1": "Cold HDD; verify that this volume type matches the access pattern.",
}

# External LLM endpoints that may receive prompt data.
EXTERNAL_LLM_PROVIDERS = {
    "openai",
    "anthropic",
    "gemini",
    "google",
    "azure_openai",
}

# Higher-cost general-purpose models that may be overkill for simple tasks.
# Recheck provider pricing and task quality before using these as migration advice.
EXPENSIVE_MODELS = {
    "gpt-4o",
    "gpt-4-turbo",
    "gpt-4",
    "o1",
    "o3",
    "gpt-6.2-astra",
    "gpt-6.2-sol",
    "gpt-6.1-terra",
    "claude-3-opus",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-fable-5-2",
    "gemini-4-carbon",
    "gemini-4-neon",
    "gemini-4-argon",
}
CHEAP_ALTERNATIVES = {
    "gpt-4o": "gpt-4o-mini",
    "gpt-4-turbo": "gpt-4o-mini",
    "gpt-4": "gpt-4o-mini",
    "o1": "gpt-4o-mini",
    "o3": "gpt-4o-mini",
    "claude-3-opus": "claude-3-5-haiku",
    "gpt-6.2-astra": "gpt-6.2-sol",
    "gpt-6.2-sol": "gpt-6-luna",
    "gpt-6.1-terra": "gpt-6-luna",
    "claude-opus-5-5": "claude-sonnet-5-5",
    "claude-sonnet-5-5": "claude-haiku-5-5",
    "claude-fable-5-2": "claude-opus-5-5",
    "gemini-4-carbon": "gemini-4-hydrogen",
    "gemini-4-neon": "gemini-4-hydrogen",
    "gemini-4-argon": "gemini-4-hydrogen",
}

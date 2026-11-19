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

# GPU / accelerator instance families — expensive, often over-provisioned for
# inference workloads that could run on quantized local models instead.
EXPENSIVE_INSTANCE_FAMILIES = {
    "g5": "GPU (A10G) — inference; consider local quantized models",
    "g4dn": "GPU (T4) — older gen, often oversized for batch inference",
    "g6": "GPU (L4) — check if T4/local model suffices",
    "gr6": "GPU (L4) — verify workload needs GPU at all",
    "p3": "GPU (V100) — high-end training; rarely justified for inference",
    "p4": "GPU (A100) — very high-end; double-check necessity",
    "p5": "GPU (H100) — top-tier; only justified for large-scale training",
    "p5e": "GPU (H100) — top-tier",
    "inf2": "Inferentia — cheaper than GPU but still evaluate necessity",
    "trn1": "Trainium — verify workload needs dedicated accelerator",
}

# Compute-heavy families that are commonly over-provisioned for web/worker loads.
OVERSIZED_COMPUTE_FAMILIES = {
    "c7i.4xl": "16 vCPU — likely oversized for typical web workloads",
    "c7i.8xl": "32 vCPU — likely oversized for typical web workloads",
    "m7i.4xl": "16 vCPU — likely oversized",
    "m7i.8xl": "32 vCPU — likely oversized",
    "r7i.4xl": "16 vCPU / 128 GiB — likely oversized",
}

# EBS volume types that waste money vs. the modern default.
SUBOPTIMAL_EBS_TYPES = {
    "gp2": "Legacy SSD — gp3 is ~20% cheaper and tunable IOPS/throughput",
    "io1": "Provisioned IOPS — expensive; use gp3 unless latency-critical",
    "io2": "Provisioned IOPS — expensive; use gp3 unless latency-critical",
    "st1": "Throughput HDD — only for sequential large datasets",
    "sc1": "Cold HDD — only for archival access",
}

# NAT Gateway is ~$0.045/hr (~$32/mo) plus $0.045/GB. Flag every instance so the
# user can decide if a single AZ NAT or VPC endpoints would suffice.
NAT_GATEWAY_MONTHLY_BASE_USD = 32.40

# Vendor endpoints we treat as out-of-country data transfer for KVKK purposes.
# A finding is raised when sensitive-looking data is sent to these providers.
FOREIGN_LLM_PROVIDERS = {
    "openai": {"country": "US", "endpoint_host": "api.openai.com"},
    "anthropic": {"country": "US", "endpoint_host": "api.anthropic.com"},
    "gemini": {"country": "US", "endpoint_host": "generativelanguage.googleapis.com"},
    "google": {"country": "US", "endpoint_host": "generativelanguage.googleapis.com"},
    "azure_openai": {"country": "EU/US", "endpoint_host": "*.openai.azure.com"},
}

# Cheap-and-cheerful models vs. overkill-for-simple-tasks models. We flag
# expensive models used for simple NLP tasks (summarize, classify, FAQ).
EXPENSIVE_MODELS = {"gpt-4o", "gpt-4-turbo", "gpt-4", "o1", "o3", "claude-3-opus"}
CHEAP_ALTERNATIVES = {
    "gpt-4o": "gpt-4o-mini",
    "gpt-4-turbo": "gpt-4o-mini",
    "gpt-4": "gpt-4o-mini",
    "o1": "gpt-4o-mini",
    "o3": "gpt-4o-mini",
    "claude-3-opus": "claude-3-5-haiku",
}

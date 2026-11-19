"""LLM token cost simulation.

Prices are USD per 1M tokens (input / output). They change over time; this
module centralizes them so the calculator has one source of truth. Local
quantized models run on the user's own hardware, so their marginal API cost is
$0 — the whole point of the savings pitch.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# model -> (input USD / 1M tokens, output USD / 1M tokens).
# Baseline figures; verify against provider pricing pages before quoting a customer.
MODEL_PRICING: dict[str, tuple[float, float]] = {
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4-turbo": (10.00, 30.00),
    "gpt-4": (30.00, 60.00),
    "o1": (15.00, 60.00),
    "o3": (15.00, 60.00),
    "claude-3-opus": (15.00, 75.00),
    "claude-3-5-sonnet": (3.00, 15.00),
    "claude-3-5-haiku": (0.80, 4.00),
    "gemini-1.5-pro": (1.25, 5.00),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.00),
}

# Local quantized models: zero marginal API cost.
LOCAL_MODEL_COST = 0.0

# Right-sized cloud alternative for a task; used in downgrade suggestions.
RIGHTSIZED_ALTERNATIVE = "gpt-4o-mini"

DEFAULT_INPUT_TOKENS = 800
DEFAULT_OUTPUT_TOKENS = 200
DAYS_PER_MONTH = 30


@dataclass
class LLMCostEstimate:
    model: str
    daily_requests: int
    avg_input_tokens: int
    avg_output_tokens: int
    monthly_api_cost: float
    local_monthly_cost: float
    monthly_savings: float
    alternative_model: Optional[str] = None
    alternative_monthly_cost: Optional[float] = None


class LLMPricing:
    """Read-only access to the model price table."""

    @staticmethod
    def price_for(model: str) -> Optional[tuple[float, float]]:
        """Return (input, output) USD per 1M tokens, or None if unknown."""
        if not model:
            return None
        return MODEL_PRICING.get(model.lower())

    @staticmethod
    def is_expensive(model: str) -> bool:
        return model.lower() in {"gpt-4o", "gpt-4-turbo", "gpt-4", "o1", "o3", "claude-3-opus"}


def estimate_llm_monthly_cost(
    model: str,
    daily_requests: int,
    avg_input_tokens: int = DEFAULT_INPUT_TOKENS,
    avg_output_tokens: int = DEFAULT_OUTPUT_TOKENS,
) -> Optional[LLMCostEstimate]:
    """Compute monthly cloud cost vs. local quantized model for one workload."""
    pricing = LLMPricing.price_for(model)
    if pricing is None:
        return None
    in_price, out_price = pricing
    per_request = (
        avg_input_tokens * in_price / 1_000_000
        + avg_output_tokens * out_price / 1_000_000
    )
    monthly_api = round(per_request * daily_requests * DAYS_PER_MONTH, 2)
    savings = round(monthly_api - LOCAL_MODEL_COST, 2)

    alt = RIGHTSIZED_ALTERNATIVE if model.lower() != RIGHTSIZED_ALTERNATIVE else None
    alt_cost = None
    if alt:
        a_in, a_out = MODEL_PRICING[alt]
        alt_per = (
            avg_input_tokens * a_in / 1_000_000
            + avg_output_tokens * a_out / 1_000_000
        )
        alt_cost = round(alt_per * daily_requests * DAYS_PER_MONTH, 2)

    return LLMCostEstimate(
        model=model,
        daily_requests=daily_requests,
        avg_input_tokens=avg_input_tokens,
        avg_output_tokens=avg_output_tokens,
        monthly_api_cost=monthly_api,
        local_monthly_cost=LOCAL_MODEL_COST,
        monthly_savings=savings,
        alternative_model=alt,
        alternative_monthly_cost=alt_cost,
    )

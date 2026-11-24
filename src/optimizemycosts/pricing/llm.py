"""LLM token cost simulation.

Prices are reference USD per 1M tokens (input / output). They change over time;
the calculator does not fetch live provider pricing. Local quantized models
have no provider API charge, but hardware, energy, and operational costs are
not included.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

from optimizemycosts.config import CHEAP_ALTERNATIVES, EXPENSIVE_MODELS

REFERENCE_PRICE_CHECKED_AT = date(2026, 11, 19)

# model -> (input USD / 1M tokens, output USD / 1M tokens).
# Sources checked 2026-11-19: developers.openai.com/api/docs/models,
# platform.claude.com/docs/en/about-claude/pricing, aistudio.google.com/docs/pricing.
# Older entries are retained as reference rates; verify before quoting a customer.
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
    # Current text-model rates checked against provider docs on 2026-11-19.
    # Prices are USD per MTok for standard API inference, excluding cache/batch.
    "gpt-6.2-astra": (8.00, 40.00),
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6-luna": (0.10, 0.50),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.00, 40.00),
    "gemini-4-carbon": (2.00, 10.00),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-4-argon": (2.00, 10.00),
    "gemini-3.8-flash": (0.75, 3.75),
}

# Announced provider price changes, kept date-aware so future estimates do not
# continue using a rate after its published effective date.
SCHEDULED_MODEL_PRICES: dict[str, tuple[date, tuple[float, float]]] = {
    "gemini-4-carbon": (date(2026, 12, 1), (4.00, 20.00)),
    "gemini-4-argon": (date(2026, 12, 1), (4.00, 20.00)),
    "gemini-3.8-flash": (date(2027, 1, 1), (1.50, 7.50)),
}

# Local quantized models: zero marginal API cost.
LOCAL_MODEL_COST = 0.0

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
    def price_for(
        model: str, *, as_of: Optional[date] = None
    ) -> Optional[tuple[float, float]]:
        """Return (input, output) USD per 1M tokens, or None if unknown."""
        if not model:
            return None
        model = model.lower()
        price = MODEL_PRICING.get(model)
        scheduled = SCHEDULED_MODEL_PRICES.get(model)
        if scheduled and (as_of or date.today()) >= scheduled[0]:
            return scheduled[1]
        return price

    @staticmethod
    def is_expensive(model: str) -> bool:
        return model.lower() in EXPENSIVE_MODELS


def estimate_llm_monthly_cost(
    model: str,
    daily_requests: int,
    avg_input_tokens: int = DEFAULT_INPUT_TOKENS,
    avg_output_tokens: int = DEFAULT_OUTPUT_TOKENS,
) -> Optional[LLMCostEstimate]:
    """Compute monthly cloud cost vs. local quantized model for one workload."""
    if daily_requests < 0 or avg_input_tokens < 0 or avg_output_tokens < 0:
        return None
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

    alt = CHEAP_ALTERNATIVES.get(model.lower())
    alt_cost = None
    alternative_pricing = LLMPricing.price_for(alt) if alt else None
    if alt and alternative_pricing:
        a_in, a_out = alternative_pricing
        alt_per = (
            avg_input_tokens * a_in / 1_000_000
            + avg_output_tokens * a_out / 1_000_000
        )
        alt_cost = round(alt_per * daily_requests * DAYS_PER_MONTH, 2)
    else:
        alt = None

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

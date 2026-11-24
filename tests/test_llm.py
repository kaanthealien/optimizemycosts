from datetime import date

from optimizemycosts.pricing.llm import LLMPricing, estimate_llm_monthly_cost
from optimizemycosts.cli import app
from typer.testing import CliRunner


def test_expensive_model_has_savings():
    est = estimate_llm_monthly_cost("gpt-4o", daily_requests=1000)
    assert est is not None
    assert est.monthly_api_cost > 0
    assert est.local_monthly_cost == 0.0
    assert est.monthly_savings == est.monthly_api_cost
    assert est.alternative_model == "gpt-4o-mini"
    assert est.alternative_monthly_cost is not None
    assert est.alternative_monthly_cost < est.monthly_api_cost


def test_unknown_model_returns_none():
    assert estimate_llm_monthly_cost("does-not-exist", daily_requests=100) is None


def test_zero_requests_zero_cost():
    est = estimate_llm_monthly_cost("gpt-4o", daily_requests=0)
    assert est is not None
    assert est.monthly_api_cost == 0.0
    assert est.monthly_savings == 0.0


def test_negative_usage_is_not_estimated():
    assert estimate_llm_monthly_cost("gpt-4o", daily_requests=-1) is None


def test_current_models_have_provider_specific_alternatives():
    claude = estimate_llm_monthly_cost("claude-opus-5-5", daily_requests=1000)
    openai = estimate_llm_monthly_cost("gpt-6.2-astra", daily_requests=1000)

    assert claude is not None
    assert claude.alternative_model == "claude-sonnet-5-5"
    assert claude.alternative_monthly_cost < claude.monthly_api_cost
    assert openai is not None
    assert openai.alternative_model == "gpt-6.2-sol"
    assert openai.alternative_monthly_cost < openai.monthly_api_cost


def test_scheduled_model_price_changes_use_effective_date():
    assert LLMPricing.price_for(
        "gemini-4-carbon", as_of=date(2026, 11, 30)
    ) == (2.0, 10.0)
    assert LLMPricing.price_for(
        "gemini-4-carbon", as_of=date(2026, 12, 1)
    ) == (4.0, 20.0)


def test_llm_cli_rejects_negative_usage():
    result = CliRunner().invoke(app, ["llm", "--daily", "-1"])

    assert result.exit_code == 2
    assert "non-negative" in result.output


def test_llm_cli_redirects_unknown_model_to_provider_pricing():
    result = CliRunner().invoke(
        app, ["llm", "--model", "claude-unknown", "--daily", "10"]
    )

    assert result.exit_code == 2
    assert "No estimate was produced" in result.output
    assert "https://www.anthropic.com/pricing" in result.output

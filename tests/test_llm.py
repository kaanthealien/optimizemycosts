from optimizemycosts.pricing.llm import estimate_llm_monthly_cost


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

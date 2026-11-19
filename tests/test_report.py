import json

from rich.console import Console

from optimizemycosts.models import Category, Currency, Finding, Severity
from optimizemycosts.report.terminal import render_report


def _sample() -> list[Finding]:
    return [
        Finding(
            category=Category.OVER_PROVISIONING,
            severity=Severity.HIGH,
            title="GPU instance",
            description="g5.xlarge",
            file="main.tf",
            current_monthly_cost=420.0,
            optimized_monthly_cost=0.0,
            current_currency=Currency.USD,
            recommendation="Use a local quantized model.",
        ),
        Finding(
            category=Category.KVKK_RISK,
            severity=Severity.HIGH,
            title="Personal data sent abroad (KVKK)",
            description="email in prompt",
            file="app.py",
            line=10,
            recommendation="Redact PII.",
        ),
    ]


def test_json_output_contains_findings_and_summary():
    text = render_report(_sample(), Console(quiet=True), json_output=True)
    assert text is not None
    payload = json.loads(text)
    assert payload["summary"]["total_findings"] == 2
    assert payload["summary"]["estimated_monthly_savings_usd"] == 420.0
    assert len(payload["findings"]) == 2


def test_text_render_does_not_raise():
    render_report(_sample(), Console(quiet=True))

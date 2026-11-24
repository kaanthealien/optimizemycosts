import json
from io import StringIO

from rich.console import Console

from optimizemycosts.models import Category, Currency, Finding, Severity
from optimizemycosts.report.terminal import render_markdown, render_report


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
            category=Category.COMPLIANCE_RISK,
            severity=Severity.HIGH,
            title="External LLM data handling requires review",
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
    compliance = next(
        finding
        for finding in payload["findings"]
        if finding["category"] == "compliance-risk"
    )
    assert "KVKK" not in json.dumps(compliance)


def test_text_render_does_not_raise():
    output = StringIO()
    render_report(
        _sample(),
        Console(file=output, force_terminal=False, width=200),
    )
    assert "Privacy & Compliance Risks" in output.getvalue()
    assert "KVKK" not in output.getvalue()


def test_text_render_uses_english_scan_labels_and_scope_note():
    output = StringIO()
    render_report(
        [
            Finding(
                category=Category.COST_CHANGE,
                severity=Severity.INFO,
                title="Planned price change",
                description="",
                file="main.tf",
                resource_name="aws_instance.api",
                current_monthly_cost=10.0,
                optimized_monthly_cost=20.0,
            )
        ],
        Console(file=output, force_terminal=False, width=200),
    )

    rendered = output.getvalue()
    assert "OptimizeMyCosts — local scan results" in rendered
    assert "Monthly cost estimate vs. alternative" in rendered
    assert "File" in rendered
    assert "Resource" in rendered
    assert "Category" in rendered
    assert "Current estimate" in rendered
    assert "Alternative" in rendered
    assert "Price difference" in rendered
    assert "Recommendation" in rendered
    assert "Evidence / assumptions" in rendered
    assert "not actual account spend" in rendered
    assert "Recommendations for the same" in rendered


def test_documentation_reference_is_visible_in_terminal_and_markdown():
    url = "https://aws.amazon.com/vpc/faqs/"
    finding = Finding(
        category=Category.COST_CHANGE,
        severity=Severity.INFO,
        title="VPC has no direct AWS service charge",
        description=f"A VPC has no direct charge. AWS reference: {url}",
        resource_type="aws_vpc",
        resource_name="aws_vpc.main",
        current_monthly_cost=0.0,
        optimized_monthly_cost=0.0,
        evidence=f"AWS reference: {url}",
        meta={"documentation_url": url},
    )
    output = StringIO()
    render_report(
        [finding],
        Console(file=output, force_terminal=True, color_system="standard", width=200),
    )

    assert "\x1b]8;id=" in output.getvalue()
    assert f";{url}\x1b\\" in output.getvalue()
    payload_text = render_report([finding], Console(quiet=True), json_output=True)
    assert payload_text is not None
    markdown = render_markdown(json.loads(payload_text))
    assert f"[AWS documentation]({url})" in markdown


def test_summary_does_not_add_alternatives_for_the_same_resource():
    findings = [
        Finding(
            category=Category.OVER_PROVISIONING,
            severity=Severity.LOW,
            title="Graviton alternative",
            description="",
            file="main.tf",
            resource_type="aws_instance",
            resource_name="app",
            current_monthly_cost=100.0,
            optimized_monthly_cost=80.0,
        ),
        Finding(
            category=Category.OVER_PROVISIONING,
            severity=Severity.LOW,
            title="Right-sizing candidate",
            description="",
            file="main.tf",
            resource_type="aws_instance",
            resource_name="app",
            current_monthly_cost=100.0,
            optimized_monthly_cost=50.0,
        ),
    ]

    text = render_report(findings, Console(quiet=True), json_output=True)

    assert text is not None
    payload = json.loads(text)
    assert payload["summary"]["estimated_monthly_savings_usd"] == 50.0
    assert "not actual account spend" in payload["pricing_basis"]


def test_plan_price_change_is_not_counted_as_recommendation_savings():
    finding = Finding(
        category=Category.COST_CHANGE,
        severity=Severity.INFO,
        title="Planned price change",
        description="",
        current_monthly_cost=10.0,
        optimized_monthly_cost=20.0,
        evidence="aws_instance.api: t3.small -> t3.medium",
        assumptions=["730 hours/month"],
    )

    text = render_report(
        [finding],
        Console(quiet=True),
        json_output=True,
        scan_mode="terraform-plan-json",
        pricing_checked_at="2026-11-19T12:00:00+00:00",
    )

    assert text is not None
    payload = json.loads(text)
    assert payload["summary"]["estimated_monthly_savings_usd"] is None
    assert payload["findings"][0]["estimated_monthly_change"] == 10.0
    assert payload["findings"][0]["evidence"] == finding.evidence
    assert payload["findings"][0]["assumptions"] == finding.assumptions
    assert payload["pricing_checked_at"] == "2026-11-19T12:00:00+00:00"
    assert payload["scanned_at"]

    output = StringIO()
    render_report([finding], Console(file=output, force_terminal=False, width=200))
    assert finding.evidence in output.getvalue()
    assert finding.assumptions[0] in output.getvalue()

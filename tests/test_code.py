from pathlib import Path

from optimizemycosts.models import Category
from optimizemycosts.scanner.code import CodeScanner

FIXTURES = Path(__file__).parent / "fixtures" / "code"


def test_detects_expensive_model_choice():
    findings = CodeScanner().scan(FIXTURES)
    model_findings = [f for f in findings if f.category == Category.AI_MODEL_CHOICE]
    assert any("gpt-4o" in f.title for f in model_findings)


def test_detects_kvkk_risk_with_personal_data():
    findings = CodeScanner().scan(FIXTURES)
    kvkk = [f for f in findings if f.category == Category.KVKK_RISK]
    # At least one HIGH finding because the file contains email + phone.
    high = [f for f in kvkk if f.severity.value == "high"]
    assert high
    assert "KVKK" in high[0].title or "personal data" in high[0].title.lower()

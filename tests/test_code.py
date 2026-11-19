from pathlib import Path

from optimizemycosts.models import Category
from optimizemycosts.scanner.code import CodeScanner

FIXTURES = Path(__file__).parent / "fixtures" / "code"


def test_detects_expensive_model_choice():
    findings = CodeScanner().scan(FIXTURES)
    model_findings = [f for f in findings if f.category == Category.AI_MODEL_CHOICE]
    assert any("gpt-4o" in f.title for f in model_findings)


def test_detects_hardcoded_secret():
    findings = CodeScanner().scan(FIXTURES)
    secrets = [f for f in findings if f.category == Category.HARDCODED_SECRET]
    # OPENAI_API_KEY literal + inline api_key= passed to a call.
    assert len(secrets) >= 1
    assert all(f.severity.value == "high" for f in secrets)
    names = " ".join(f.title for f in secrets)
    assert "OPENAI_API_KEY" in names or "api_key" in names


def test_kvkk_escalates_to_high_with_hardcoded_credential():
    findings = CodeScanner().scan(FIXTURES)
    kvkk = [f for f in findings if f.category == Category.KVKK_RISK]
    high = [f for f in kvkk if f.severity.value == "high"]
    assert high
    assert "KVKK" in high[0].title


def test_does_not_flag_placeholder_secrets():
    import textwrap
    from optimizemycosts.scanner.code import _is_real_secret

    assert not _is_real_secret("xxx")
    assert not _is_real_secret("your-key-here")
    assert not _is_real_secret("<api_key>")
    assert _is_real_secret("sk-proj-9a8f2b1c7d4e6a3f0b9c1d2e3f4a5b6c")

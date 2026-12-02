import pytest


@pytest.fixture(autouse=True)
def _no_ambient_aws_region(monkeypatch):
    """The CLI reads AWS_REGION / AWS_DEFAULT_REGION like Terraform; tests must not depend on the shell."""
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)

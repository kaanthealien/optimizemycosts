from pathlib import Path

from optimizemycosts.models import Category
from optimizemycosts.scanner.terraform import TerraformScanner

FIXTURES = Path(__file__).parent / "fixtures" / "terraform"


def test_detects_overprovisioned_gpu_instance():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    titles = [f.title for f in findings]
    assert any("g5.xlarge" in t for t in titles)
    gpu = [f for f in findings if f.category == Category.OVER_PROVISIONING and "g5" in str(f.meta.get("family", ""))]
    assert gpu
    assert gpu[0].severity.value == "high"


def test_detects_oversized_compute():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    oversized = [f for f in findings if "c7i.4xl" in f.title]
    assert oversized
    assert oversized[0].category == Category.OVER_PROVISIONING


def test_detects_nat_gateway():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    nat = [f for f in findings if f.resource_type == "aws_nat_gateway"]
    assert len(nat) == 1
    assert nat[0].current_monthly_cost == 32.40
    assert nat[0].category == Category.NETWORKING


def test_detects_suboptimal_ebs_types():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    storage = [f for f in findings if f.category == Category.STORAGE]
    vol_types = [str(f.meta.get("volume_type")) for f in storage if f.meta.get("volume_type")]
    assert "gp2" in vol_types
    assert "io1" in vol_types

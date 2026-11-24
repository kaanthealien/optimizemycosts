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
    assert gpu[0].severity.value == "low"


def test_detects_oversized_compute():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    oversized = [f for f in findings if "c7i.4xl" in f.title]
    assert oversized
    assert oversized[0].category == Category.OVER_PROVISIONING


def test_detects_nat_gateway():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    nat = [f for f in findings if f.resource_type == "aws_nat_gateway"]
    assert len(nat) == 1
    assert nat[0].current_monthly_cost is None
    assert nat[0].optimized_monthly_cost is None
    assert nat[0].category == Category.NETWORKING


def test_detects_suboptimal_ebs_types():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    storage = [f for f in findings if f.category == Category.STORAGE]
    vol_types = [str(f.meta.get("volume_type")) for f in storage if f.meta.get("volume_type")]
    assert "gp2" in vol_types
    assert "io1" in vol_types


def test_detects_rds_waste_and_graviton():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    rds_findings = [f for f in findings if f.resource_type == "aws_db_instance"]
    assert any("Multi-AZ" in f.title for f in rds_findings)
    assert any("Graviton" in f.title or "db.t4g" in f.recommendation for f in rds_findings)
    assert any("storage_type" in str(f.meta) for f in rds_findings)


def test_detects_lambda_architecture():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    lambda_findings = [f for f in findings if f.resource_type == "aws_lambda_function"]
    assert len(lambda_findings) == 1
    assert "arm64" in lambda_findings[0].recommendation


def test_detects_s3_missing_lifecycle():
    findings = TerraformScanner(region="eu-central-1").scan(FIXTURES)
    s3_findings = [f for f in findings if f.resource_type == "aws_s3_bucket"]
    assert len(s3_findings) == 1
    assert "lifecycle" in s3_findings[0].title.lower()


def test_does_not_infer_dynamic_architecture_or_default_rds_storage(tmp_path):
    (tmp_path / "main.tf").write_text(
        """
        resource "aws_lambda_function" "api" {
          architectures = var.architectures
        }

        resource "aws_db_instance" "database" {
          engine        = var.engine
          instance_class = "db.t3.medium"
        }
        """
    )

    findings = TerraformScanner(region="eu-central-1").scan(tmp_path)

    assert not any(f.resource_type == "aws_lambda_function" for f in findings)
    assert not any(f.meta.get("storage_type") for f in findings)
    rds = [f for f in findings if f.resource_type == "aws_db_instance"]
    assert rds
    assert all(f.meta["engine"] != "postgres" for f in rds)


def test_terraform_scanner_skips_terragrunt_generated_cache(tmp_path):
    cache = tmp_path / ".terragrunt-cache" / "module"
    cache.mkdir(parents=True)
    (cache / "main.hcl").write_text(
        'resource "aws_instance" "cached" { instance_type = "m7i.8xlarge" }'
    )

    assert TerraformScanner().scan(tmp_path) == []

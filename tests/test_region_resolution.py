"""Where the assumed region comes from, and what happens when it cannot be priced."""
import json

from typer.testing import CliRunner

from optimizemycosts.cli import app

RUNNER = CliRunner()


def _estimate(path, *args, env=None):
    result = RUNNER.invoke(app, ["estimate", str(path), "--offline", "--json", *args], env=env)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_region_comes_from_cli_then_environment_then_default(tmp_path):
    (tmp_path / "main.tf").write_text('resource "aws_nat_gateway" "n" {}')
    default = _estimate(tmp_path)
    assert (default["region_assumption"], default["region_assumption_source"]) == ("eu-central-1", "default")
    environment = _estimate(tmp_path, env={"AWS_REGION": "us-east-1"})
    assert (environment["region_assumption"], environment["region_assumption_source"]) == ("us-east-1", "environment")
    assert environment["resources"][0]["region"] == "us-east-1"
    fallback = _estimate(tmp_path, env={"AWS_DEFAULT_REGION": "eu-west-1"})
    assert fallback["region_assumption"] == "eu-west-1"
    explicit = _estimate(tmp_path, "--region", "us-west-2", env={"AWS_REGION": "us-east-1"})
    assert (explicit["region_assumption"], explicit["region_assumption_source"]) == ("us-west-2", "cli")
    # A malformed environment value is ignored rather than used.
    ignored = _estimate(tmp_path, env={"AWS_REGION": "not a region"})
    assert ignored["region_assumption_source"] == "default"


def test_unresolved_provider_region_is_assumed_only_from_an_explicit_region(tmp_path):
    (tmp_path / "main.tf").write_text("""
        variable "region" {}
        provider "aws" { region = var.region }
        resource "aws_nat_gateway" "n" {}
    """)
    unknown = _estimate(tmp_path, env={"AWS_REGION": "us-east-1"})["resources"][0]
    # Terraform does not read the environment when the provider sets a region, so neither do we.
    assert unknown["monthly_usd"] is None and "pass --region" in unknown["reason"]
    assumed = _estimate(tmp_path, "--region", "us-east-1")["resources"][0]
    assert (assumed["region"], assumed["region_source"], assumed["status"]) == ("us-east-1", "user-assumed", "partial")


def test_regions_outside_the_bundled_catalog_explain_how_to_price_them(tmp_path):
    (tmp_path / "main.tf").write_text("""
        provider "aws" { region = "eu-north-1" }
        resource "aws_nat_gateway" "n" {}
    """)
    row = _estimate(tmp_path)["resources"][0]
    assert row["monthly_usd"] is None
    assert "eu-north-1 is not in the bundled catalog" in row["reason"] and "aws-regional" in row["reason"]
    result = RUNNER.invoke(app, ["estimate", str(tmp_path), "--offline", "--region", "ap-south-1"])
    assert result.exit_code == 2 and "aws-regional" in result.output

from datetime import datetime, timezone

from optimizemycosts.enrich import enrich_findings
from optimizemycosts.models import Category, Finding, Severity
from optimizemycosts.pricing.aws import CatalogPrice


class StubPricing:
    def __init__(self):
        self.ec2_prices = {}
        self.rds_prices = {}
        self.rds_calls = []

    def available(self):
        return True

    def on_demand_monthly(self, instance_type):
        return self.ec2_prices.get(instance_type)

    def rds_on_demand_monthly(
        self, instance_type, region=None, multi_az=False, engine=None
    ):
        self.rds_calls.append((instance_type, multi_az, engine))
        return self.rds_prices.get((instance_type, multi_az, engine))


def _finding(resource_type, meta, category=Category.OVER_PROVISIONING):
    return Finding(
        category=category,
        severity=Severity.LOW,
        title="Cost review",
        description="",
        resource_type=resource_type,
        resource_name="example",
        meta=meta,
    )


def test_missing_alternative_price_does_not_become_zero_savings():
    finding = _finding(
        "aws_instance",
        {"instance_type": "t3.medium", "alternative": "t4g.medium"},
    )
    pricing = StubPricing()
    pricing.ec2_prices = {"t3.medium": 50.0}

    assert enrich_findings([finding], pricing)
    assert finding.current_monthly_cost == 50.0
    assert finding.optimized_monthly_cost is None
    assert finding.estimated_monthly_savings is None


def test_no_explicit_alternative_means_no_optimized_cost():
    finding = _finding("aws_instance", {"instance_type": "g5.xlarge"})
    pricing = StubPricing()
    pricing.ec2_prices = {"g5.xlarge": 100.0}

    enrich_findings([finding], pricing)

    assert finding.current_monthly_cost == 100.0
    assert finding.optimized_monthly_cost is None


def test_rds_pricing_uses_engine_and_only_explicit_alternative():
    finding = _finding(
        "aws_db_instance",
        {
            "instance_type": "db.t3.medium",
            "alternative": "db.t4g.medium",
            "engine": "postgres",
        },
    )
    pricing = StubPricing()
    pricing.rds_prices = {
        ("db.t3.medium", False, "postgres"): 80.0,
        ("db.t4g.medium", False, "postgres"): 60.0,
    }

    enrich_findings([finding], pricing)

    assert finding.current_monthly_cost == 80.0
    assert finding.optimized_monthly_cost == 60.0
    assert pricing.rds_calls == [
        ("db.t3.medium", False, "postgres"),
        ("db.t4g.medium", False, "postgres"),
    ]


def test_finding_records_live_catalog_quote_provenance():
    finding = _finding(
        "aws_instance",
        {"instance_type": "m7i.large", "alternative": "m7g.large"},
    )

    class QuotePricing:
        region = "me-central-1"
        pricing_checked_at = datetime(2026, 11, 20, tzinfo=timezone.utc)

        @staticmethod
        def available():
            return True

        @staticmethod
        def on_demand_hourly_quote(instance_type, region):
            return CatalogPrice(
                amount=0.1 if instance_type == "m7i.large" else 0.08,
                currency="USD",
                unit="Hrs",
                effective_date="2026-11-01T00:00:00Z",
                description="EC2 On-Demand",
                sku=instance_type,
            )

    enrich_findings([finding], QuotePricing())

    assert finding.current_monthly_cost == 73.0
    assert finding.optimized_monthly_cost == 58.4
    assert finding.meta["catalog_pricing"]["region"] == "me-central-1"
    assert finding.meta["catalog_pricing"]["current"]["effective_date"] == "2026-11-01T00:00:00Z"

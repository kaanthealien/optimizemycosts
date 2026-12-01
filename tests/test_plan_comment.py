from scripts.render_plan_comment import render


def test_render_plan_comment_never_presents_unknown_prices_as_zero():
    markdown = render(
        {
            "catalog_published_at": "2026-11-20T03:48:50Z",
            "pricing_source": "AWS public Price List catalog",
            "unsupported_aws_resource_changes": 2,
            "summary": {"total_findings": 3},
            "findings": [
                {
                    "category": "cost-change",
                    "resource_name": "aws_instance.api",
                    "region": "eu-central-1",
                    "current_monthly_cost": 10.0,
                    "optimized_monthly_cost": None,
                    "estimated_monthly_change": None,
                },
                {
                    "category": "cost-change",
                    "resource_name": "aws_elasticache_replication_group.cache",
                    "region": "eu-central-1",
                    "current_monthly_cost": 27.74,
                    "optimized_monthly_cost": 55.48,
                    "estimated_monthly_change": 27.74,
                },
            ],
        }
    )

    assert "OptimizeMyCosts plan review" in markdown
    assert "aws_instance.api" in markdown
    assert "unsupported resources are never presented as zero cost" in markdown
    assert "| Findings | 3 |" in markdown
    assert "+27.74" in markdown


def test_render_plan_comment_separates_known_change_from_unknown_resources():
    markdown = render(
        {
            "unsupported_aws_resource_changes": 0,
            "summary": {"total_findings": 2},
            "cost_completeness": {
                "counts": {"unknown": 1}, "is_complete": False,
                "unknown_resources": ["aws_nat_gateway.egress"],
            },
            "findings": [
                {"category": "cost-change", "resource_name": "aws_instance.a", "region": "us-east-1",
                 "current_monthly_cost": 0.0, "optimized_monthly_cost": 10.0,
                 "estimated_monthly_change": 10.0},
                {"category": "cost-change", "resource_name": "aws_nat_gateway.egress",
                 "region": "us-east-1", "current_monthly_cost": None,
                 "optimized_monthly_cost": None, "estimated_monthly_change": None},
            ],
        }
    )
    assert "Known monthly change (modeled components only)" in markdown
    assert "| Resources with unknown cost | 1 |" in markdown
    assert "| Cost estimate complete | no |" in markdown
    assert "Unknown cost, not zero: `aws_nat_gateway.egress`" in markdown
    assert "does not guarantee" in markdown

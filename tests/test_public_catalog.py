import gzip
import hashlib
import json
from contextlib import contextmanager
from dataclasses import replace
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.pricing.aws import PublicCatalogPricing


def test_bundled_catalog_checksum_matches_sidecar():
    data_dir = Path(__file__).parents[1] / "src" / "optimizemycosts" / "data"
    catalog_path = data_dir / "aws-price-catalog.json.gz"
    expected = (data_dir / "aws-price-catalog.json.gz.sha256").read_text(
        encoding="ascii"
    ).strip()

    assert hashlib.sha256(catalog_path.read_bytes()).hexdigest() == expected


def test_bundled_redshift_node_prices_cover_all_configured_regions():
    regions = json.loads(
        (Path(__file__).parents[1] / "data" / "aws-price-regions.json").read_text()
    )
    for region in regions:
        pricing = PublicCatalogPricing(region=region, offline=True)
        quote = pricing.redshift_node_hourly_quote("ra3.xlplus")
        assert quote is not None, region
        assert quote.amount > 0
        assert quote.catalog_publication_date


def test_bundled_opensearch_data_node_prices_cover_all_configured_regions():
    regions = json.loads(
        (Path(__file__).parents[1] / "data" / "aws-price-regions.json").read_text()
    )
    for region in regions:
        quote = PublicCatalogPricing(region=region, offline=True).opensearch_node_hourly_quote("m6g.large.search")
        assert quote is not None, region
        assert quote.amount > 0 and quote.catalog_publication_date


def _catalog_bytes(region="eu-central-1"):
    payload = {
        "schema_version": 1,
        "generated_at": "2026-11-20T00:00:00+00:00",
        "source": "AWS public Price List offer files",
        "source_publication_dates": {region: "2026-11-20T03:48:50Z"},
        "prices": [
            {
                "kind": "ec2_instance",
                "attributes": {
                    "instanceType": "m7i.large",
                    "regionCode": region,
                    "operatingSystem": "Linux",
                    "tenancy": "Shared",
                    "capacitystatus": "Used",
                    "preInstalledSw": "NA",
                    "operation": "RunInstances",
                },
                "sku": "ec2-sku",
                "unit": "Hrs",
                "amount": 0.1,
                "currency": "USD",
                "effective_date": "2026-11-01T00:00:00Z",
                "description": "EC2 On-Demand",
            },
            {
                "kind": "elasticache_instance",
                "attributes": {
                    "instanceType": "cache.t3.small",
                    "regionCode": region,
                    "cacheEngine": "Redis",
                },
                "sku": "cache-redis",
                "unit": "Hrs",
                "amount": 0.038,
                "currency": "USD",
                "effective_date": "2026-11-01T00:00:00Z",
                "description": "ElastiCache Redis node-hour",
            },
            {
                "kind": "fargate_x86_vcpu",
                "attributes": {"regionCode": region},
                "sku": "fargate-x86-vcpu",
                "unit": "Hrs",
                "amount": 0.04656,
                "currency": "USD",
                "effective_date": "2026-11-01T00:00:00Z",
                "description": "Fargate x86 vCPU",
            },
            {
                "kind": "fargate_x86_memory",
                "attributes": {"regionCode": region},
                "sku": "fargate-x86-memory",
                "unit": "Hrs",
                "amount": 0.00511,
                "currency": "USD",
                "effective_date": "2026-11-01T00:00:00Z",
                "description": "Fargate x86 memory",
            },
            {
                "kind": "public_ipv4",
                "attributes": {
                    "group": "VPCPublicIPv4Address",
                    "regionCode": region,
                    "usagetype": "EUC1-PublicIPv4:InUseAddress",
                },
                "sku": "public-ipv4-sku",
                "unit": "Hrs",
                "amount": 0.005,
                "currency": "USD",
                "effective_date": "2026-11-17T00:00:00Z",
                "description": "Public IPv4 address hourly charge",
            },
            {
                "kind": "public_ipv4",
                "attributes": {
                    "group": "VPCPublicIPv4Address",
                    "regionCode": region,
                    "usagetype": "EUC1-PublicIPv4:IdleAddress",
                },
                "sku": "public-ipv4-idle-sku",
                "unit": "Hrs",
                "amount": 0.005,
                "currency": "USD",
                "effective_date": "2026-11-17T00:00:00Z",
                "description": "Idle public IPv4 address hourly charge",
            },
        ],
    }
    return gzip.compress(json.dumps(payload).encode())


class _Response:
    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        return None

    def iter_raw(self):
        yield self.content


def test_public_catalog_fetches_without_credentials_and_caches(monkeypatch, tmp_path):
    calls = []

    @contextmanager
    def fake_stream(method, url, **kwargs):
        calls.append((method, url))
        yield _Response(_catalog_bytes())

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", fake_stream)
    pricing = PublicCatalogPricing(
        region="eu-central-1",
        catalog_url="https://example.test/catalog.json.gz",
        cache_dir=tmp_path,
    )

    assert pricing.available()
    quote = pricing.on_demand_hourly_quote("m7i.large")
    assert quote is not None
    assert quote.amount == 0.1
    assert quote.source == "AWS public Price List catalog"
    assert quote.catalog_publication_date == "2026-11-20T03:48:50Z"
    assert pricing.on_demand_monthly("m7i.large") == 73.0
    cache_quote = pricing.elasticache_on_demand_hourly_quote(
        "cache.t3.small", "redis"
    )
    assert cache_quote is not None
    assert cache_quote.amount == 0.038
    fargate_quote = pricing.fargate_hourly_quote(512, 1024, "X86_64")
    assert fargate_quote is not None
    assert fargate_quote.amount == 0.04656 * 0.5 + 0.00511
    ipv4_quote = pricing.public_ipv4_hourly_quote()
    assert ipv4_quote is not None
    assert ipv4_quote.amount == 0.005
    assert len(calls) == 1


def test_public_catalog_rejects_missing_region_without_guessing(monkeypatch, tmp_path):
    @contextmanager
    def fake_stream(method, url, **kwargs):
        yield _Response(_catalog_bytes(region="us-east-1"))

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", fake_stream)
    pricing = PublicCatalogPricing(
        region="eu-central-1",
        catalog_url="https://example.test/catalog.json.gz",
        cache_dir=tmp_path,
    )

    assert not pricing.available()
    assert pricing.pricing_errors == {"PublicCatalogRegion"}
    assert pricing.on_demand_hourly("m7i.large") is None


def test_public_catalog_uses_stale_cache_when_refresh_fails(monkeypatch, tmp_path):
    cache_path = tmp_path / "optimizemycosts" / "aws-price-catalog.json.gz"
    cache_path.parent.mkdir(parents=True)
    cache_path.write_bytes(_catalog_bytes())

    @contextmanager
    def failing_stream(method, url, **kwargs):
        raise OSError("network down")
        yield

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", failing_stream)
    monkeypatch.setattr(
        "optimizemycosts.pricing.aws.PUBLIC_CATALOG_CACHE_TTL", __import__("datetime").timedelta(0)
    )
    pricing = PublicCatalogPricing(
        region="eu-central-1",
        catalog_url="https://example.test/catalog.json.gz",
        cache_dir=tmp_path,
    )

    assert pricing.available()
    assert pricing.pricing_errors == {"PublicCatalogStaleCache"}
    assert pricing.on_demand_hourly("m7i.large") == 0.1


def test_public_catalog_uses_bundled_snapshot_if_network_and_cache_are_missing(
    monkeypatch, tmp_path
):
    @contextmanager
    def failing_stream(method, url, **kwargs):
        raise OSError("network down")
        yield

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", failing_stream)
    pricing = PublicCatalogPricing(
        region="eu-central-1",
        catalog_url="https://example.test/catalog.json.gz",
        cache_dir=tmp_path,
    )

    assert pricing.available()
    quote = pricing.on_demand_hourly_quote("m7i.large")
    assert quote is not None
    assert quote.amount > 0
    assert quote.source == "AWS public Price List catalog"
    cache_quote = pricing.elasticache_on_demand_hourly_quote(
        "cache.t3.small", "redis"
    )
    assert cache_quote is not None
    assert cache_quote.amount > 0
    assert pricing.pricing_errors == {"PublicCatalogBundledFallback"}


def test_offline_catalog_uses_bundled_snapshot_without_network_or_cache(monkeypatch, tmp_path):
    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline mode must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", unexpected_network)
    cache_path = tmp_path / "optimizemycosts" / "aws-price-catalog.json.gz"
    cache_path.parent.mkdir(parents=True)
    cache_path.write_bytes(_catalog_bytes())
    pricing = PublicCatalogPricing(region="eu-central-1", cache_dir=tmp_path, offline=True)

    assert pricing.available()
    quote = pricing.on_demand_hourly_quote("t3.micro")
    assert quote is not None
    assert quote.amount > 0
    assert pricing.catalog_published_at
    assert not pricing.pricing_errors


def test_cli_defaults_to_public_catalog_and_rejects_the_removed_api_source(monkeypatch, tmp_path):
    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline mode must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", unexpected_network)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps({
        "format_version": "1.2",
        "resource_changes": [{
            "address": "aws_instance.demo",
            "mode": "managed",
            "type": "aws_instance",
            "change": {
                "actions": ["create"],
                "before": None,
                "after": {"instance_type": "t3.micro"},
            },
        }],
    }))
    runner = CliRunner()
    result = runner.invoke(app, ["scan-plan", str(plan_path), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["pricing_source"] == "AWS public Price List catalog"
    assert payload["findings"][0]["optimized_monthly_cost"] is not None

    # The live pricing API is gone: the option no longer exists.
    result = runner.invoke(app, ["scan-plan", str(plan_path), "--offline", "--pricing-source", "api"])
    assert result.exit_code == 2


def test_offline_plan_reports_unsupported_public_catalog_region(tmp_path):
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps({
        "format_version": "1.2",
        "resource_changes": [{
            "address": "aws_lb.example",
            "mode": "managed",
            "type": "aws_lb",
            "change": {
                "actions": ["create"],
                "before": None,
                "after": {"load_balancer_type": "application"},
            },
        }],
    }))
    result = CliRunner().invoke(app, [
        "scan-plan", str(plan_path), "--region", "eu-north-1", "--offline", "--json",
    ])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert "does not include eu-north-1" in payload["pricing_note"]
    assert "AWS Pricing API unavailable" not in payload["pricing_note"]
    assert all(f["estimated_monthly_change"] is None for f in payload["findings"])


@pytest.mark.parametrize("mixed_dates", [False, True])
def test_static_estimate_reports_known_components_and_unknowns_offline(monkeypatch, tmp_path, mixed_dates):
    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline mode must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", unexpected_network)
    if mixed_dates:
        find_price = PublicCatalogPricing._find_catalog_price

        def find_price_with_different_date(self, catalog, service_code, filters, *, units):
            quote = find_price(self, catalog, service_code, filters, units=units)
            if quote is not None and service_code == "AWSELB":
                return replace(quote, catalog_publication_date="1900-01-01T00:00:00Z")
            return quote

        monkeypatch.setattr(PublicCatalogPricing, "_find_catalog_price", find_price_with_different_date)
    (tmp_path / "main.tf").write_text("""
        resource "aws_instance" "web" { instance_type = "t3.micro" count = 2 }
        resource "aws_instance" "dynamic" { instance_type = var.instance_type }
        resource "aws_instance" "unknown_count" { instance_type = "t3.micro" count = var.count }
        resource "aws_instance" "aliased" { instance_type = "t3.micro" provider = aws.other }
        resource "aws_instance" "other_region" { instance_type = "t3.micro" region = "us-west-2" }
        resource "aws_instance" "dedicated" { instance_type = "t3.micro" tenancy = "dedicated" }
        resource "aws_instance" "spot" {
          instance_type = "t3.micro"
          instance_market_options { market_type = "spot" }
        }
        resource "aws_nat_gateway" "nat" {}
        resource "aws_lb" "alb" { load_balancer_type = "application" count = 2 }
        resource "aws_lb" "nlb" { load_balancer_type = "network" }
        resource "aws_lb" "dynamic" { load_balancer_type = var.lb_type }
        resource "aws_s3_bucket" "data" {}
        module "child" { source = "./child" }
    """)
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    resources = {row["address"]: row for row in payload["resources"]}
    instance = resources["aws_instance.web"]
    assert instance["status"] == "partial"
    assert instance["monthly_usd"] == round(
        instance["catalog_pricing"]["unit_price"] * 730 * 2, 2
    )
    assert resources["aws_nat_gateway.nat"]["monthly_usd"] > 0
    for address, count in (("aws_lb.alb", 2), ("aws_lb.nlb", 1)):
        lb = resources[address]
        assert lb["status"] == "partial"
        assert lb["monthly_usd"] == round(lb["catalog_pricing"]["unit_price"] * 730 * count, 2)
    for address in ("aws_instance.dynamic", "aws_instance.unknown_count",
                    "aws_instance.aliased", "aws_instance.dedicated",
                    "aws_instance.spot", "aws_s3_bucket.data", "aws_lb.dynamic"):
        assert resources[address]["monthly_usd"] is None
        assert resources[address]["status"] == "unknown"
    assert resources["aws_instance.other_region"]["region"] == "us-west-2"
    assert resources["aws_instance.other_region"]["region_source"] == "resource"
    assert resources["module.child"]["status"] == "unknown"
    assert "source" in resources["module.child"]["reason"].lower()
    dates = {
        row["catalog_pricing"]["catalog_publication_date"]
        for row in resources.values() if row["catalog_pricing"]
    }
    assert all(dates)
    if len(dates) == 1:
        assert payload["catalog_publication_date"] == dates.pop()
    else:
        assert payload["catalog_publication_date"] is None
        assert "Prices use different catalog publication dates; see each resource." in payload["warnings"]
    if mixed_dates:
        assert len(dates) > 1


def test_static_no_direct_charge_has_aws_reference_and_unknown_is_not_free(monkeypatch, tmp_path):
    (tmp_path / "main.tf").write_text("""
        resource "aws_vpc" "main" {}
        resource "aws_iam_role" "role" {}
        resource "aws_unmodeled_resource" "unknown" {}
        resource "aws_vpc" "dynamic" { count = var.count }
        resource "aws_vpc" "zero" { count = 0 }
    """)
    runner = CliRunner()
    result = runner.invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    rows = {row["address"]: row for row in json.loads(result.stdout)["resources"]}
    vpc = rows["aws_vpc.main"]
    assert vpc["status"] == "no-direct-charge" and vpc["monthly_usd"] == 0
    assert vpc["documentation_url"] == "https://aws.amazon.com/vpc/faqs/"
    assert "Related usage" in vpc["reason"]
    assert rows["aws_iam_role.role"]["documentation_url"] == "https://aws.amazon.com/iam/faqs/"
    assert rows["aws_unmodeled_resource.unknown"]["monthly_usd"] is None
    assert rows["aws_vpc.dynamic"]["monthly_usd"] == 0 and rows["aws_vpc.dynamic"]["status"] == "no-direct-charge"
    assert rows["aws_vpc.zero"]["status"] == "not-created"
    assert "documentation_url" not in rows["aws_vpc.zero"]

    output = StringIO()
    monkeypatch.setattr(
        "optimizemycosts.cli.console",
        Console(file=output, force_terminal=True, width=200, color_system="truecolor", no_color=False),
    )
    result = runner.invoke(app, ["estimate", str(tmp_path), "--offline"])
    assert result.exit_code == 0, result.output
    import re

    raw_out = output.getvalue()
    plain_out = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", raw_out).split())
    assert ";https://aws.amazon.com/vpc/faqs/\x1b\\" in raw_out
    # By default not-created (count = 0) resources are hidden in the terminal table and summarized.
    assert "aws_vpc.zero" not in plain_out
    assert "not created 1 (hidden; use --all to show)" in plain_out
    assert "├" in raw_out  # matrix row separators enabled

    output_all = StringIO()
    monkeypatch.setattr(
        "optimizemycosts.cli.console",
        Console(file=output_all, force_terminal=True, width=200, color_system="truecolor", no_color=False),
    )
    result_all = runner.invoke(app, ["estimate", str(tmp_path), "--offline", "--all"])
    assert result_all.exit_code == 0, result_all.output
    plain_all = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", output_all.getvalue()).split())
    assert "aws_vpc.zero" in plain_all
    assert "not created 1" in plain_all
    assert "use --all to show" not in plain_all


def test_static_estimate_rejects_empty_or_invalid_root(tmp_path):
    runner = CliRunner()
    empty = runner.invoke(app, ["estimate", str(tmp_path), "--offline"])
    assert empty.exit_code == 2
    assert "No Terraform files or Terragrunt units found" in empty.output
    (tmp_path / "broken.tf").write_text("resource {")
    invalid = runner.invoke(app, ["estimate", str(tmp_path), "--offline"])
    assert invalid.exit_code == 2
    assert "Could not parse" in invalid.output and "broken.tf" in invalid.output


def test_static_estimate_prices_rds_and_ebs_only_with_known_inputs(monkeypatch, tmp_path):
    def unexpected_network(*args, **kwargs):
        raise AssertionError("offline mode must not access the network")

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", unexpected_network)
    (tmp_path / "main.tf").write_text("""
        resource "aws_db_instance" "postgres" {
          engine = "postgres"
          instance_class = "db.t3.micro"
          multi_az = false
          count = 2
        }
        resource "aws_db_instance" "unresolved" {
          engine = "postgres"
          instance_class = "db.t3.micro"
          multi_az = var.multi_az
        }
        resource "aws_ebs_volume" "gp2" { type = "gp2" size = 100 }
        resource "aws_ebs_volume" "gp3" {
          type = "gp3"
          size = 100
          iops = 3000
          throughput = 125
          count = 2
        }
        resource "aws_ebs_volume" "unknown_performance" { type = "gp3" size = 100 }
        resource "aws_ebs_volume" "extra_iops" {
          type = "gp3"
          size = 100
          iops = 6000
          throughput = 125
        }
        resource "aws_ebs_volume" "dynamic_size" { type = "gp2" size = var.size }
        resource "aws_eks_cluster" "regional" { count = 2 }
        resource "aws_eks_cluster" "outposts" { outpost_config {} }
    """)
    result = CliRunner().invoke(app, ["estimate", str(tmp_path), "--offline", "--json"])
    assert result.exit_code == 0, result.output
    rows = {r["address"]: r for r in json.loads(result.output)["resources"]}
    for address, quantity in (
        ("aws_db_instance.postgres", 1460),
        ("aws_ebs_volume.gp2", 100),
        ("aws_ebs_volume.gp3", 200),
        # An omitted gp3 performance setting is the included baseline (3,000 IOPS, 125 MiB/s).
        ("aws_ebs_volume.unknown_performance", 100),
    ):
        row = rows[address]
        assert row["status"] == "partial"
        assert row["catalog_pricing"]["quantity"] == quantity
        assert row["monthly_usd"] == round(row["catalog_pricing"]["unit_price"] * quantity, 2)
    assert rows["aws_ebs_volume.extra_iops"]["status"] == "partial"
    assert rows["aws_ebs_volume.extra_iops"]["monthly_usd"] > rows["aws_ebs_volume.unknown_performance"]["monthly_usd"]
    for address in ("aws_db_instance.unresolved",
                    "aws_ebs_volume.dynamic_size",
                    "aws_eks_cluster.outposts"):
        assert rows[address]["status"] == "unknown"
        assert rows[address]["monthly_usd"] is None
    cluster = rows["aws_eks_cluster.regional"]
    assert cluster["status"] == "scenario"
    assert cluster["monthly_usd"] == round(cluster["catalog_pricing"]["unit_price"] * 1460, 2)
    assert "Standard-support scenario" in cluster["reason"]


def test_bundled_catalog_has_supported_quotes_for_all_configured_regions(
    monkeypatch, tmp_path
):
    regions_path = Path(__file__).parents[1] / "data" / "aws-price-regions.json"
    regions = json.loads(regions_path.read_text(encoding="utf-8"))
    expected_regions = {
        "eu-central-1",
        "eu-west-1",
        "us-east-1",
        "us-west-2",
        "ap-southeast-1",
        "ap-northeast-1",
    }
    assert set(regions) == expected_regions

    @contextmanager
    def failing_stream(method, url, **kwargs):
        raise OSError("network disabled in region coverage test")
        yield

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", failing_stream)

    for region in regions:
        pricing = PublicCatalogPricing(
            region=region,
            cache_dir=tmp_path / region,
        )
        assert pricing.available()

        quotes = {
            "EC2": pricing.on_demand_hourly_quote("t3.micro", region),
            "RDS": pricing.rds_on_demand_hourly_quote(
                "db.t3.micro", region, engine="postgres"
            ),
            "ElastiCache": pricing.elasticache_on_demand_hourly_quote(
                "cache.t3.micro", "redis", region
            ),
            "EBS": pricing.ebs_storage_quote("gp3", region),
            "NAT Gateway": pricing.nat_gateway_hourly_quote(region),
            "Public IPv4": pricing.public_ipv4_hourly_quote(region),
            "ALB": pricing.load_balancer_hourly_quote("application", region),
            "NLB": pricing.load_balancer_hourly_quote("network", region),
            "EKS standard": pricing.eks_standard_cluster_hourly_quote(region),
            "Fargate x86": pricing.fargate_hourly_quote(
                256, 512, "X86_64", region
            ),
            "Fargate ARM": pricing.fargate_hourly_quote(
                256, 512, "ARM64", region
            ),
        }
        missing = [service for service, quote in quotes.items() if quote is None]
        assert not missing, f"{region} is missing quotes for: {', '.join(missing)}"
        assert all(quote.amount > 0 for quote in quotes.values() if quote is not None)


def test_scan_plan_uses_public_catalog_without_an_aws_profile(monkeypatch, tmp_path):
    @contextmanager
    def fake_stream(method, url, **kwargs):
        yield _Response(_catalog_bytes())

    monkeypatch.setattr("optimizemycosts.pricing.aws.httpx.stream", fake_stream)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(
            {
                "format_version": "1.2",
                "resource_changes": [
                    {
                        "address": "aws_instance.demo",
                        "mode": "managed",
                        "type": "aws_instance",
                        "change": {
                            "actions": ["create"],
                            "before": None,
                            "after": {"instance_type": "m7i.large"},
                        },
                    },
                    {
                        "address": "aws_elasticache_replication_group.demo",
                        "mode": "managed",
                        "type": "aws_elasticache_replication_group",
                        "change": {
                            "actions": ["create"],
                            "before": None,
                            "after": {
                                "engine": "redis",
                                "node_type": "cache.t3.small",
                                "number_cache_clusters": 1,
                                "cluster_mode": [],
                            },
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    result = CliRunner().invoke(
        app,
        ["scan-plan", str(plan_path), "--pricing-source", "public", "--fetch", "--json"],
        env={"XDG_CACHE_HOME": str(tmp_path / "cache")},
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    finding = next(
        row for row in payload["findings"] if row["category"] == "cost-change"
    )
    assert payload["pricing_source"] == "AWS public Price List catalog"
    assert payload["catalog_published_at"] == "2026-11-20T03:48:50Z"
    assert finding["current_monthly_cost"] == 0.0
    assert finding["optimized_monthly_cost"] == 73.0
    cache_finding = next(
        row
        for row in payload["findings"]
        if row["resource_type"] == "aws_elasticache_replication_group"
    )
    assert cache_finding["current_monthly_cost"] == 0.0
    assert cache_finding["optimized_monthly_cost"] == 27.74


def test_public_catalog_rejects_oversized_uncompressed_payload(monkeypatch):
    from optimizemycosts.pricing import aws as aws_pricing

    monkeypatch.setattr(aws_pricing, "PUBLIC_CATALOG_MAX_UNCOMPRESSED_BYTES", 64)
    compressed = gzip.compress(b"{" + b" " * 128 + b"}")
    pricing = PublicCatalogPricing(region="eu-central-1", offline=True)

    with pytest.raises(ValueError, match="uncompressed size limit"):
        pricing._read_catalog(compressed)

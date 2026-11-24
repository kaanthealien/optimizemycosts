import gzip
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path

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
        ["scan-plan", str(plan_path), "--pricing-source", "public", "--json"],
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

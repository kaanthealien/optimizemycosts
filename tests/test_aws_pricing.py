import json
from datetime import timedelta

import optimizemycosts.pricing.aws as aws_pricing
from optimizemycosts.pricing.aws import AWSPricing


class StubClient:
    def __init__(self, price_list):
        self.price_list = price_list
        self.filters = None
        self.calls = 0

    def get_products(self, **kwargs):
        self.calls += 1
        self.filters = kwargs["Filters"]
        return {"PriceList": self.price_list}


def _product_with_dimensions(
    dimensions, *, sku="sku", effective_date="2026-01-01T00:00:00Z", attributes=None,
):
    return json.dumps(
        {
            "product": {"sku": sku, **({"attributes": attributes} if attributes else {})},
            "terms": {
                "OnDemand": {
                    "term": {
                        "effectiveDate": effective_date,
                        "priceDimensions": {
                            str(index): dimension
                            for index, dimension in enumerate(dimensions)
                        }
                    }
                }
            }
        }
    )


def test_rds_pricing_filters_engine_and_hourly_dimension(monkeypatch):
    client = StubClient(
        [
            _product_with_dimensions(
                [
                    {"unit": "Quantity", "pricePerUnit": {"USD": "900"}},
                    {"unit": "Hrs", "pricePerUnit": {"USD": "0.12"}},
                ]
            )
        ]
    )
    pricing = AWSPricing(region="eu-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    price = pricing.rds_on_demand_hourly(
        "db.t3.medium", engine="postgres"
    )

    assert price == 0.12
    assert pricing.pricing_checked_at is not None
    assert {
        f["Field"]: f["Value"] for f in client.filters
    }["databaseEngine"] == "PostgreSQL"


def test_load_balancer_api_selects_regional_hourly_product(monkeypatch):
    client = StubClient([_product_with_dimensions([
        {"unit": "Hrs", "pricePerUnit": {"USD": "0.025"}},
    ])])
    pricing = AWSPricing(region="eu-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    quote = pricing.load_balancer_hourly_quote("application")
    assert quote is not None and quote.amount == 0.025
    filters = {item["Field"]: item["Value"] for item in client.filters}
    assert filters["regionCode"] == "eu-central-1"
    assert filters["productFamily"] == "Load Balancer-Application"
    assert filters["operation"] == "LoadBalancing:Application"
    assert filters["locationType"] == "AWS Region"
    assert filters["groupDescription"] == "LoadBalancer hourly usage by Application Load Balancer"
    assert pricing.load_balancer_hourly_quote("gateway") is None


def test_redshift_api_uses_only_flat_compute_node_dimensions(monkeypatch):
    def product(sku, usage, end_range, price):
        return json.dumps({
            "product": {
                "sku": sku,
                "productFamily": "Compute Instance",
                "attributes": {
                    "servicecode": "AmazonRedshift",
                    "regionCode": "eu-central-1",
                    "locationType": "AWS Region",
                    "instanceType": "ra3.xlplus",
                    "operation": "RunComputeNode:0001",
                    "usagetype": usage,
                },
            },
            "terms": {"OnDemand": {"term": {"priceDimensions": {
                "dimension": {
                    "unit": "Hrs", "beginRange": "0", "endRange": end_range,
                    "pricePerUnit": {"USD": price},
                }
            }}}},
        })

    client = StubClient([
        product("node", "EUC1-Node:ra3.xlplus", "Inf", "1.298"),
        product("other", "EUC1-ConcurrencyScaling:ra3.xlplus", "Inf", "0.1"),
        product("tiered", "EUC1-Node:ra3.xlplus", "100", "0.2"),
    ])
    pricing = AWSPricing(region="eu-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)
    quote = pricing.redshift_node_hourly_quote("ra3.xlplus")
    assert quote is not None
    assert (quote.sku, quote.amount) == ("node", 1.298)
    filters = {item["Field"]: item["Value"] for item in client.filters}
    assert filters["regionCode"] == "eu-central-1"
    assert filters["operation"] == "RunComputeNode:0001"


def test_opensearch_api_excludes_extended_support_and_tiered_prices(monkeypatch):
    def product(sku, usage, end_range, price):
        return json.dumps({
            "product": {
                "sku": sku,
                "productFamily": "Amazon OpenSearch Service Instance",
                "attributes": {
                    "servicecode": "AmazonES", "regionCode": "eu-central-1",
                    "locationType": "AWS Region", "instanceType": "m6g.large.search",
                    "operation": "ESDomain", "usagetype": usage,
                },
            },
            "terms": {"OnDemand": {"term": {"priceDimensions": {
                "dimension": {
                    "unit": "Hrs", "beginRange": "0", "endRange": end_range,
                    "pricePerUnit": {"USD": price},
                }
            }}}},
        })

    client = StubClient([
        product("node", "EUC1-ESInstance:m6g.large", "Inf", "0.12"),
        product("extended", "EUC1-EnhancedOSExtendedSupport:m6g.large", "Inf", "0.2"),
        product("tiered", "EUC1-ESInstance:m6g.large", "100", "0.01"),
    ])
    pricing = AWSPricing(region="eu-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)
    quote = pricing.opensearch_node_hourly_quote("m6g.large.search")
    assert quote is not None
    assert (quote.sku, quote.amount) == ("node", 0.12)
    assert {item["Field"]: item["Value"] for item in client.filters}["operation"] == "ESDomain"


def test_elasticache_pricing_excludes_extended_support_skus(monkeypatch):
    def product(sku, usage_type, amount):
        return json.dumps(
            {
                "product": {
                    "sku": sku,
                    "attributes": {"usagetype": usage_type},
                },
                "terms": {
                    "OnDemand": {
                        "term": {
                            "effectiveDate": "2026-11-01T00:00:00Z",
                            "priceDimensions": {
                                "dimension": {
                                    "unit": "Hrs",
                                    "pricePerUnit": {"USD": str(amount)},
                                }
                            },
                        }
                    }
                },
            }
        )

    client = StubClient(
        [
            product("redis-standard", "EUC1-NodeUsage:cache.t3.small", 0.038),
            product(
                "redis-extended",
                "EUC1-ExtendedSupportYr3-NodeUsage:cache.t3.small",
                0.061,
            ),
        ]
    )
    pricing = AWSPricing(region="eu-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    quote = pricing.elasticache_on_demand_hourly_quote(
        "cache.t3.small", "redis"
    )

    assert quote is not None
    assert quote.amount == 0.038
    assert quote.sku == "redis-standard"
    filters = {item["Field"]: item["Value"] for item in client.filters}
    assert filters["cacheEngine"] == "Redis"
    assert filters["productFamily"] == "Cache Instance"


def test_rds_price_is_unknown_for_unsupported_engine(monkeypatch):
    client = StubClient([])
    pricing = AWSPricing(region="eu-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    assert pricing.rds_on_demand_hourly("db.m5.large", engine="sqlserver-se") is None
    assert client.filters is None


def test_catalog_ignores_unused_capacity_reservation_dimensions(monkeypatch):
    client = StubClient(
        [
            _product_with_dimensions(
                [
                    {
                        "unit": "Hrs",
                        "pricePerUnit": {"USD": "0.08"},
                        "description": "unused capacity reservation hour",
                    },
                    {
                        "unit": "Hrs",
                        "pricePerUnit": {"USD": "0.09"},
                        "description": "instance hour running MySQL",
                    },
                ]
            )
        ]
    )
    pricing = AWSPricing(region="eu-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    assert pricing.rds_on_demand_hourly("db.t3.medium", engine="mysql") == 0.09


def test_ec2_catalog_quote_uses_region_code_and_caches(monkeypatch):
    client = StubClient(
        [
            _product_with_dimensions(
                [{"unit": "Hrs", "pricePerUnit": {"USD": "0.12"}}],
                sku="ec2-sku",
                effective_date="2026-11-01T00:00:00Z",
            )
        ]
    )
    pricing = AWSPricing(region="me-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    first = pricing.on_demand_hourly_quote("m7i.large")
    second = pricing.on_demand_hourly_quote("m7i.large")

    assert first == second
    assert first is not None
    assert first.amount == 0.12
    assert first.sku == "ec2-sku"
    assert first.effective_date == "2026-11-01T00:00:00Z"
    assert client.calls == 1
    filters = {item["Field"]: item["Value"] for item in client.filters}
    assert filters["regionCode"] == "me-central-1"
    assert filters["instanceType"] == "m7i.large"


def test_catalog_query_paginates_and_rejects_ambiguous_prices(monkeypatch):
    class PagedClient:
        def __init__(self):
            self.requests = []

        def get_products(self, **kwargs):
            self.requests.append(kwargs)
            if "NextToken" not in kwargs:
                return {
                    "PriceList": [
                        _product_with_dimensions(
                            [{"unit": "Hrs", "pricePerUnit": {"USD": "0.12"}}],
                            sku="first",
                        )
                    ],
                    "NextToken": "next",
                }
            return {
                "PriceList": [
                    _product_with_dimensions(
                        [{"unit": "Hrs", "pricePerUnit": {"USD": "0.13"}}],
                        sku="second",
                    )
                ]
            }

    client = PagedClient()
    pricing = AWSPricing()
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    assert pricing.on_demand_hourly("m7i.large") is None
    assert len(client.requests) == 2
    assert client.requests[1]["NextToken"] == "next"


def test_ebs_quotes_are_live_and_only_gp2_gp3_storage_is_supported(monkeypatch):
    client = StubClient(
        [_product_with_dimensions([{"unit": "GB-Mo", "pricePerUnit": {"USD": "0.08"}}])]
    )
    pricing = AWSPricing(region="eu-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    assert pricing.ebs_storage_monthly("gp2", 100) == 8.0
    assert pricing.ebs_storage_monthly("gp3", 100, iops=3000, throughput=125) == 8.0
    assert pricing.ebs_storage_monthly("gp3", 100) is None
    assert pricing.ebs_storage_monthly("io2", 100) is None
    assert pricing.ebs_storage_monthly(None, 100) is None
    filters = {item["Field"]: item["Value"] for item in client.filters}
    assert filters["volumeApiName"] == "gp3"


def test_nat_gateway_quote_returns_fixed_hourly_component(monkeypatch):
    client = StubClient(
        [_product_with_dimensions(
            [{"unit": "Hrs", "pricePerUnit": {"USD": "0.05"}}],
            attributes={"usagetype": "NatGateway-Hours"},
        )]
    )
    pricing = AWSPricing(region="ap-southeast-5")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    assert pricing.nat_gateway_monthly_base() == 36.5
    filters = {item["Field"]: item["Value"] for item in client.filters}
    assert filters["productFamily"] == "NAT Gateway"
    assert filters["regionCode"] == "ap-southeast-5"


def test_nat_gateway_quote_ignores_regional_and_transit_variants(monkeypatch):
    zonal = _product_with_dimensions(
        [{"unit": "Hrs", "pricePerUnit": {"USD": "0.045"}}], sku="zonal",
        attributes={"usagetype": "USE1-NatGateway-Hours"},
    )
    variants = [
        _product_with_dimensions(
            [{"unit": "Hrs", "pricePerUnit": {"USD": "0.099"}}], sku=f"variant-{name}",
            attributes={"usagetype": usage},
        )
        for name, usage in (
            ("regional", "USE1-RegionalNatGateway-Hours"),
            ("bytes", "USE1-NatGateway-Bytes"),
            ("other", "USE1-NatGateway-Hours-Extra"),
        )
    ]
    pricing = AWSPricing(region="us-east-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: StubClient([zonal, *variants]))
    quote = pricing.nat_gateway_hourly_quote()
    assert quote is not None and quote.sku == "zonal" and quote.amount == 0.045


def test_public_ipv4_quote_uses_region_and_public_address_group(monkeypatch):
    client = StubClient(
        [
            _product_with_dimensions(
                [{"unit": "Hrs", "pricePerUnit": {"USD": "0.005"}}],
                sku="public-ipv4-in-use",
            ),
            _product_with_dimensions(
                [{"unit": "Hrs", "pricePerUnit": {"USD": "0.005"}}],
                sku="public-ipv4-idle",
            ),
        ]
    )
    pricing = AWSPricing(region="eu-central-1")
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    quote = pricing.public_ipv4_hourly_quote()

    assert quote is not None
    assert quote.amount == 0.005
    filters = {item["Field"]: item["Value"] for item in client.filters}
    assert filters["regionCode"] == "eu-central-1"
    assert filters["group"] == "VPCPublicIPv4Address"


def test_catalog_ignores_non_finite_price_values(monkeypatch):
    client = StubClient(
        [_product_with_dimensions([{"unit": "Hrs", "pricePerUnit": {"USD": "NaN"}}])]
    )
    pricing = AWSPricing()
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    assert pricing.on_demand_hourly("m7i.large") is None


def test_failed_catalog_query_is_not_cached_and_records_service(monkeypatch):
    class RetryClient:
        def __init__(self):
            self.calls = 0

        def get_products(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("sensitive provider detail")
            return {
                "PriceList": [
                    _product_with_dimensions(
                        [{"unit": "Hrs", "pricePerUnit": {"USD": "0.12"}}]
                    )
                ]
            }

    client = RetryClient()
    pricing = AWSPricing()
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    assert pricing.on_demand_hourly("m7i.large") is None
    assert pricing.pricing_errors == {"AmazonEC2"}
    assert pricing.on_demand_hourly("m7i.large") == 0.12
    assert client.calls == 2


def test_catalog_cache_expires_so_updated_rates_are_fetched(monkeypatch):
    class ChangingClient:
        def __init__(self):
            self.calls = 0

        def get_products(self, **kwargs):
            self.calls += 1
            price = "0.10" if self.calls == 1 else "0.20"
            return {
                "PriceList": [
                    _product_with_dimensions(
                        [{"unit": "Hrs", "pricePerUnit": {"USD": price}}]
                    )
                ]
            }

    client = ChangingClient()
    pricing = AWSPricing()
    monkeypatch.setattr(aws_pricing, "PRICE_CACHE_TTL", timedelta(0))
    monkeypatch.setattr(pricing, "_get_client", lambda: client)

    assert pricing.on_demand_hourly("m7i.large") == 0.1
    assert pricing.on_demand_hourly("m7i.large") == 0.2
    assert client.calls == 2

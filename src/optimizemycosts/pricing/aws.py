"""AWS Pricing API client (dynamic, on-demand).

Uses the public AWS Price List API (``pricing`` service, us-east-1). It needs
AWS credentials to call ``GetProducts``. When credentials are missing we degrade
gracefully: costs stay ``None`` and the report tells the user to run with a
configured profile. No static fallback prices are shipped, per the brief:
pricing stays dynamic.
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Optional

import boto3

from optimizemycosts.config import DEFAULT_REGION, PRICING_REGION

# AWS region code -> Pricing API "location" display name.
REGION_TO_LOCATION = {
    "us-east-1": "US East (N. Virginia)",
    "us-east-2": "US East (Ohio)",
    "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)",
    "eu-central-1": "EU (Frankfurt)",
    "eu-west-1": "EU (Ireland)",
    "eu-west-2": "EU (London)",
    "eu-west-3": "EU (Paris)",
    "eu-north-1": "EU (Stockholm)",
    "ap-south-1": "Asia Pacific (Mumbai)",
    "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-northeast-1": "Asia Pacific (Tokyo)",
    "sa-east-1": "South America (Sao Paulo)",
}


class AWSPricing:
    """Thin wrapper over the boto3 ``pricing`` client with in-memory caching."""

    def __init__(
        self,
        region: str = DEFAULT_REGION,
        profile: Optional[str] = None,
    ) -> None:
        self.region = region
        self.profile = profile
        self._client = None
        self._available: Optional[bool] = None

    def _get_client(self):
        if self._client is None:
            session = (
                boto3.Session(profile_name=self.profile)
                if self.profile
                else boto3.Session()
            )
            self._client = session.client("pricing", region_name=PRICING_REGION)
        return self._client

    def available(self) -> bool:
        """True if we can actually reach the pricing service with credentials."""
        if self._available is not None:
            return self._available
        try:
            self._get_client().describe_services(MaxResults=1)
            self._available = True
        except Exception:
            self._available = False
        return self._available

    @lru_cache(maxsize=256)
    def on_demand_hourly(
        self, instance_type: str, region: Optional[str] = None
    ) -> Optional[float]:
        """Return the On-Demand USD/hour price for an EC2 instance type."""
        region = region or self.region
        location = REGION_TO_LOCATION.get(region)
        if location is None:
            return None
        try:
            resp = self._get_client().get_products(
                ServiceCode="AmazonEC2",
                Filters=[
                    {"Type": "TERM_MATCH", "Field": "instanceType", "Value": instance_type},
                    {"Type": "TERM_MATCH", "Field": "location", "Value": location},
                    {"Type": "TERM_MATCH", "Field": "operatingSystem", "Value": "Linux"},
                    {"Type": "TERM_MATCH", "Field": "capacitystatus", "Value": "Used"},
                    {"Type": "TERM_MATCH", "Field": "tenancy", "Value": "Shared"},
                    {"Type": "TERM_MATCH", "Field": "preInstalledSw", "Value": "NA"},
                ],
            )
        except Exception:
            return None

        for entry in resp.get("PriceList", []):
            try:
                data = json.loads(entry)
            except json.JSONDecodeError:
                continue
            on_demand = data.get("terms", {}).get("OnDemand", {})
            for term in on_demand.values():
                for dim in term.get("priceDimensions", {}).values():
                    ppu = dim.get("pricePerUnit", {})
                    if "USD" in ppu:
                        try:
                            return round(float(ppu["USD"]), 5)
                        except (TypeError, ValueError):
                            continue
        return None

    def on_demand_monthly(self, instance_type: str, region: Optional[str] = None) -> Optional[float]:
        """Hourly price * 730 (AWS billing convention for a month)."""
        hourly = self.on_demand_hourly(instance_type, region)
        if hourly is None:
            return None
        return round(hourly * 730, 2)

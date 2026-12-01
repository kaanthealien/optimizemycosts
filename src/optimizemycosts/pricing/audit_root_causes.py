"""Evidence-bound root causes for usage-rule catalog audit mismatches.

A cause is attached only when its documented scope matches the failing row.
Anything else stays ``unclassified``: a missing catalog product is not proof that
AWS does not offer the service, and it is never a reason to price a resource.
"""

from __future__ import annotations

import re
from typing import Any

CHECKED_AT = "2026-12-01"

_REGION = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d+$")
_LOCAL_ZONE = re.compile(r"^([a-z]{2}(?:-[a-z]+)+-\d+)-[a-z]+-\d+$")

# AWS documentation: Apache Spark version 3.5 for Athena "is available in the following AWS Regions".
# https://docs.aws.amazon.com/athena/latest/ug/notebooks-spark-considerations-and-limitations.html
ATHENA_SPARK_REGIONS = frozenset({
    "ap-south-1", "ap-northeast-2", "ap-southeast-1", "ap-southeast-2", "ap-northeast-1",
    "ca-central-1", "eu-central-1", "eu-west-1", "eu-west-2", "eu-west-3", "eu-north-1",
    "sa-east-1", "us-east-1", "us-east-2", "us-west-2",
})

_ATHENA_DOC = "https://docs.aws.amazon.com/athena/latest/ug/notebooks-spark-considerations-and-limitations.html"
_S3_LZ_DOC = "https://docs.aws.amazon.com/AmazonS3/latest/userguide/directory-bucket-data-residency.html"
_SNS_GOV_FIFO = "https://aws.amazon.com/about-aws/whats-new/2023/12/amazon-sns-fifo-topics-aws-govcloud-us-regions/"
_SNS_GOV_ARCHIVE = (
    "https://aws.amazon.com/about-aws/whats-new/2024/11/amazon-sns-message-archiving-replay-fifo-topics-govcloud/"
)


def location_kind(code: str | None) -> str:
    """Classify a price-list location code; only ``region`` values are Terraform provider regions."""
    if not code:
        return "unknown"
    if _REGION.fullmatch(code):
        return "region"
    if _LOCAL_ZONE.fullmatch(code):
        return "local-zone"
    return "non-region"


def _evidence(source: str, scope: str) -> dict[str, str]:
    return {"source": source, "checked_at": CHECKED_AT, "scope": scope}


def classify_mismatch(
    offer_code: str, usage_field: str, region: str | None, reason_code: str,
) -> dict[str, Any] | None:
    """Return a reviewed root cause, or None when no evidence-bound cause applies."""
    if reason_code != "usage_type_no_match" or region is None:
        return None
    kind = location_kind(region)

    if offer_code == "AmazonAthena" and usage_field == "monthly_spark_billable_dpu_hours":
        if kind == "region" and region not in ATHENA_SPARK_REGIONS:
            return {
                "code": "feature_not_offered_in_region",
                "summary": "Athena Spark is not offered in this region, so the catalog has no Spark SKU.",
                "action": "No rule change. Keep the resource unknown in this region.",
                "evidence": [_evidence(
                    _ATHENA_DOC,
                    "Lists the Regions where Apache Spark in Athena is available; this Region is not listed.",
                )],
            }
        return None

    if offer_code == "AmazonS3" and usage_field == "standard_storage_gb_month" and kind == "local-zone":
        return {
            "code": "storage_class_not_published_in_local_zone",
            "summary": (
                "The catalog publishes only S3 One Zone-IA storage for this Local Zone; "
                "S3 Standard general purpose storage is not priced here."
            ),
            "action": "No rule change. Keep S3 Standard unknown for Local Zone locations.",
            "evidence": [_evidence(
                _S3_LZ_DOC,
                "States that directory buckets in Dedicated Local Zones support S3 Express One Zone and "
                "One Zone-IA. Catalog observation covers this location; the document names Dedicated "
                "Local Zones only.",
            )],
        }

    if kind in {"local-zone", "non-region"} and offer_code in {
        "AmazonS3", "AmazonCloudWatch", "AmazonDynamoDB",
    }:
        return {
            "code": "non_provider_region_location",
            "summary": (
                "This price-list location is not a Terraform provider region, so a resource cannot be "
                "configured to run in it. It is an audit scope issue, not a rule defect."
            ),
            "action": "Report separately from region audits; do not price resources from this location.",
            "evidence": [_evidence(
                "https://docs.aws.amazon.com/general/latest/gr/rande.html",
                "Location code does not have the form of an AWS Region code. Derived from the code "
                "pattern and the cached catalog index only.",
            )],
        }

    if (
        offer_code == "AmazonSNS" and usage_field == "monthly_fifo_publish_requests"
        and region in {"us-gov-east-1", "us-gov-west-1"}
    ):
        return {
            "code": "catalog_data_gap_service_available",
            "summary": (
                "AWS announced SNS FIFO topics for GovCloud, but the catalog publishes no FIFO request "
                "SKU for this region. The price is unknown."
            ),
            "action": (
                "Keep unknown. Do not reuse another region's price. Re-check after the next catalog "
                "publication and confirm the GovCloud price page."
            ),
            "evidence": [
                _evidence(_SNS_GOV_FIFO, "Announces SNS FIFO topics in the AWS GovCloud (US) Regions."),
                _evidence(_SNS_GOV_ARCHIVE, "Announces FIFO archiving and replay in both GovCloud Regions."),
            ],
        }
    return None

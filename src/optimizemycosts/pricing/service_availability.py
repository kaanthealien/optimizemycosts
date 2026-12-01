"""Documented regional availability used as a runtime guard, with its source.

These sets come from AWS documentation, not from the price catalog. A region
outside a set means the configuration cannot exist there, so no price is derived.
"""

CHECKED_AT = "2026-12-01"

ATHENA_SPARK_DOC = "https://docs.aws.amazon.com/athena/latest/ug/notebooks-spark-considerations-and-limitations.html"

# Apache Spark version 3.5 in Athena.
ATHENA_SPARK_35_REGIONS = frozenset({
    "ap-south-1", "ap-northeast-2", "ap-southeast-1", "ap-southeast-2", "ap-northeast-1",
    "ca-central-1", "eu-central-1", "eu-west-1", "eu-west-2", "eu-west-3", "eu-north-1",
    "sa-east-1", "us-east-1", "us-east-2", "us-west-2",
})

# PySpark engine version 3 in Athena; the only engine the usage rule accepts.
ATHENA_PYSPARK_V3_REGIONS = frozenset({
    "ap-south-1", "ap-southeast-1", "ap-southeast-2", "ap-northeast-1",
    "eu-central-1", "eu-west-1", "us-east-1", "us-east-2", "us-west-2",
})

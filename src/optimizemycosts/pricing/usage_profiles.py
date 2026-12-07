"""Illustrative monthly usage assumptions, not measured usage."""

from decimal import Decimal
from typing import Literal

UsageProfile = Literal["small", "medium", "large"]

_FACTORS = {"small": 1, "medium": 10, "large": 100}

_BASE = {
    "aws_s3_bucket": {"standard_storage_gb_month": 100},
    "aws_lambda_function": {"monthly_requests": 1_000_000},
    "aws_cloudwatch_log_group": {"standard_custom_ingested_gb": 5, "stored_gb_month": 10},
    "aws_ecr_repository": {"active_storage_gb_month": 10},
    "aws_apigatewayv2_api": {"monthly_http_request_units": 1_000_000},
    "aws_dynamodb_table": {
        "monthly_read_request_units": 1_000_000, "monthly_write_request_units": 500_000, "stored_gb_month": 10,
    },
    "aws_kinesis_stream": {"monthly_put_payload_units": 1_000_000},
    "aws_secretsmanager_secret": {"monthly_api_calls": 1_000_000},
    "aws_kms_key": {"monthly_billable_standard_requests": 1_000_000},
    "aws_nat_gateway": {"monthly_data_processed_gb": 10},
}


def profile_usage(profile: UsageProfile, resource_type: str, attributes: dict) -> dict[str, Decimal]:
    factor = _FACTORS[profile]
    quantities = {key: Decimal(value * factor) for key, value in _BASE.get(resource_type, {}).items()}
    if resource_type == "aws_lambda_function":
        memory = attributes.get("memory_size")
        if type(memory) is int and 128 <= memory <= 32768:
            quantities["monthly_duration_gb_seconds"] = Decimal(1_000_000 * factor * memory) / Decimal(5120)
    elif resource_type == "aws_sqs_queue":
        fifo = attributes.get("fifo_queue")
        if type(fifo) is not bool:
            raise ValueError("A literal fifo_queue is required for a usage profile.")
        quantities["monthly_fifo_request_units" if fifo else "monthly_standard_request_units"] = Decimal(1_000_000 * factor)
    elif resource_type == "aws_sns_topic":
        fifo = attributes.get("fifo_topic")
        if type(fifo) is not bool:
            raise ValueError("A literal fifo_topic is required for a usage profile.")
        quantities["monthly_fifo_publish_requests" if fifo else "monthly_standard_request_units"] = Decimal(1_000_000 * factor)
    elif resource_type == "aws_athena_workgroup":
        configuration = attributes.get("configuration")
        engine = configuration.get("engine_version") if isinstance(configuration, dict) else None
        version = engine.get("selected_engine_version") if isinstance(engine, dict) else None
        if version == "Athena engine version 3":
            quantities["monthly_on_demand_sql_billable_tb"] = Decimal(factor)
        elif version == "PySpark engine version 3":
            quantities["monthly_spark_billable_dpu_hours"] = Decimal(10 * factor)
        else:
            raise ValueError("An explicit supported Athena engine is required for a usage profile.")
    elif resource_type == "aws_kinesis_stream":
        shards = attributes.get("shard_count")
        if type(shards) is not int or shards < 1:
            raise ValueError("A literal positive shard_count is required for a usage profile.")
        quantities["monthly_standard_shard_hours"] = Decimal(730 * shards)
    elif resource_type == "aws_secretsmanager_secret":
        quantities["secret_months"] = Decimal(1)
    elif resource_type == "aws_kms_key":
        quantities["key_version_months"] = Decimal(1)
    elif resource_type == "aws_nat_gateway":
        quantities["monthly_gateway_hours"] = Decimal(730)
    elif resource_type == "aws_lb":
        lb_type = attributes.get("load_balancer_type", "application")
        if lb_type not in ("application", "network"):
            raise ValueError("A supported load_balancer_type is required for a usage profile.")
        prefix = "alb" if lb_type == "application" else "nlb"
        quantities[f"monthly_{prefix}_hours"] = Decimal(730)
        quantities[f"monthly_{prefix}_lcu_hours"] = Decimal(730 * factor)
    elif resource_type == "aws_flow_log":
        dest = attributes.get("log_destination_type")
        if dest == "cloud-watch-logs":
            quantities["monthly_cloudwatch_ingested_gb"] = Decimal(50 * factor)
        elif dest == "s3":
            quantities["monthly_s3_delivered_gb"] = Decimal(50 * factor)
        else:
            raise ValueError("A literal cloud-watch-logs or s3 log_destination_type is required for a usage profile.")
    return quantities

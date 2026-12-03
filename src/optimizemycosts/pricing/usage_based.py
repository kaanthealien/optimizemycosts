"""Resource types whose cost depends on runtime usage that configuration does not state.

These stay unknown in static estimates; the reason names the billed dimension so the user
knows what to measure. Listing a type here never prices it.
"""
from __future__ import annotations

USAGE_BASED: dict[str, str] = {
    "aws_cloudwatch_log_metric_filter": "the custom metrics it publishes",
    "aws_cloudwatch_log_subscription_filter": "the log data it delivers to the destination",
    "aws_cloudwatch_event_bus": "the events published to the bus",
    "aws_cloudwatch_event_api_destination": "the API destination invocations",
    "aws_apigatewayv2_api": "the API requests and data transferred",
    "aws_apigatewayv2_stage": "the API requests and data transferred",
    "aws_scheduler_schedule": "the schedule invocations",
    "aws_pipes_pipe": "the requests processed by the pipe",
    "aws_cloudfront_function": "the function invocations",
    "aws_cloudwatch_event_archive": "the archived event data stored and processed",
    "aws_flow_log": "the volume of flow log data delivered",
    "aws_route53_record": "the DNS queries it serves (alias queries to AWS resources are free)",
    "aws_s3_object": "the stored object size, storage class and requests",
    "aws_s3_bucket_lifecycle_configuration": "the lifecycle transition requests and resulting storage",
    "aws_s3_bucket_replication_configuration": "the replicated data, requests and destination storage",
    "aws_s3_bucket_metric": "the CloudWatch request metrics enabled per filter",
    "aws_s3_bucket_inventory": "the number of objects listed",
    "aws_s3_bucket_analytics_configuration": "the number of objects monitored",
    "aws_s3_bucket_intelligent_tiering_configuration": "the objects monitored and archive tier usage",
    "aws_rds_cluster": "the Aurora storage consumed, I/O requests, backups and other usage; its instances are priced separately",
    "aws_s3_bucket_accelerate_configuration": "the data transferred with Transfer Acceleration",
}


def usage_reason(resource_type: str) -> str | None:
    dimension = USAGE_BASED.get(resource_type)
    if dimension is None:
        return None
    return f"Cost depends on usage ({dimension}), which configuration does not state; not estimated statically."

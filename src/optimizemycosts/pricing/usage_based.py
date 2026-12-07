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
    "aws_api_gateway_rest_api": "the REST API requests, data transferred and any enabled stage caching",
    "aws_cloudfront_distribution": "the data transferred out, HTTP/HTTPS requests and any dedicated IP custom SSL",
    "aws_codebuild_project": "the build duration in compute-minutes",
    "aws_codepipeline": "active pipelines (V1) or action execution minutes (V2)",
    "aws_config_config_rule": "the AWS Config rule evaluations and configuration items recorded",
    "aws_config_organization_managed_rule": "the AWS Config organization rule evaluations",
    "aws_config_configuration_recorder": "the configuration items recorded by AWS Config",
    "aws_config_conformance_pack": "the conformance pack evaluations performed by AWS Config",
    "aws_prometheus_workspace": "the metric samples ingested, active series stored and query samples processed",
    "aws_grafana_workspace": "the active editor/admin and viewer users or service accounts per billing month",
    "aws_grafana_workspace_service_account": "active service account usage billed as an editor/admin or viewer user per billing month",
    "aws_vpc_ipam": "the active IP addresses managed in IPAM Advanced tier (Free tier has no charge)",
    "aws_vpc_ipam_pool": "the active IP addresses allocated in IPAM Advanced tier",
    "aws_vpc_ipam_pool_cidr": "the active IP addresses allocated in IPAM Advanced tier",
    "aws_glue_catalog_database": "the Data Catalog objects stored and requests above the free tier",
    "aws_cognito_user_pool": "the monthly active users (MAUs) and any enabled advanced security features",
    "aws_guardduty_detector": "the volume of CloudTrail events, DNS/VPC flow logs and enabled protection plans analyzed",
    "aws_guardduty_detector_feature": "the volume of data analyzed by the enabled GuardDuty protection feature",
    "aws_securityhub_account": "the security checks and finding ingestion events processed",
    "aws_securityhub_standards_subscription": "the security standard checks evaluated per month",
    "aws_cloudtrail": "additional trails, data events, Insights events and S3 log storage",
    "aws_ecr_replication_configuration": "cross-region/cross-account data transfer and replicated image storage",
    "aws_vpc_peering_connection": "cross-AZ or cross-region data transfer over the peering connection",
    "aws_bcmdataexports_export": "S3 storage and delivery of exported billing data",
    "aws_msk_serverless_cluster": "cluster hours, partition hours, storage consumed and data transferred",
    "aws_wafv2_web_acl_logging_configuration": "the log volume delivered to CloudWatch Logs, S3 or Firehose",
    "aws_route53profiles_association": "VPC associations beyond the 100 included in each Route 53 Profile base package",
}


def usage_reason(resource_type: str) -> str | None:
    dimension = USAGE_BASED.get(resource_type)
    if dimension is None:
        return None
    return f"Cost depends on usage ({dimension}), which configuration does not state; not estimated statically."

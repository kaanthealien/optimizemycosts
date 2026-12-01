# Roadmap

## Near term

- On-demand AWS service/region catalog for existing price components ✅
- Redshift provisioned single-AZ compute-node hours in static and plan estimates ✅
- OpenSearch data-node hours in static and plan estimates ✅
- Generic indexed service catalog and raw usage tiers ✅
- Local content-addressed SQLite distribution prototype ✅
- Hosted catalog distribution, signed manifests, and weekly publication
- Validated resource adapters and usage-aware cost models for additional services
- Lazy lookups for explicitly modeled recommendation alternatives
- ECS/Fargate task CPU and memory price components ✅
- ECS service desired count scaling ✅
- ALB and NLB regional fixed hourly components in static `estimate` ✅
- ALB and NLB regional fixed-hour plan review ✅
- ALB and NLB usage-based capacity-unit components
- S3 Standard, Lambda On-Demand, CloudWatch Standard custom logs, ECR active storage,
  API Gateway HTTP, SQS requests, DynamoDB On-Demand and Standard storage, SNS
  requests, Athena SQL and Spark, and provisioned Kinesis usage
  scenarios in static `estimate` ✅
- Additional usage dimensions, shared account tiers and plan-based scenarios
- Explicit multi-component raw-SKU scenarios for unmodeled Terraform resources ✅
- Generic explicit product selectors and multi-service/location scenario batches ✅
- Offline provider-schema candidate discovery and regional usage-rule catalog audit ✅
- Offline audit snapshot comparison for price and catalog-filter drift ✅
- Evidence-bound root causes for usage-rule catalog audit mismatches ✅
- Verified NAT Gateway, EIP, EBS, ALB/NLB, EC2, RDS, ElastiCache, Redshift and OpenSearch models ✅
- ECS service (Fargate) and EKS cluster models, then the long tail of the 271 provider service families
- gp3 additional IOPS/throughput, io1/io2/st1/sc1, Regional NAT per-AZ hours and NAT data-processing usage scenarios
- Known subtotal, unknown resources and completeness in every report format ✅
- Offline provider resource coverage report with separate static and plan statuses ✅
- Validated rule authoring and promotion of new candidate models
- Evidence-based recommendation rules and alternative-price compatibility validation
- Validated automatic mappings for remaining AWS resource types and locations
- EKS standard-support cluster-hour scenario in static `estimate` ✅
- EKS extended support and plan review; WAF and Bedrock provider/model adapters
- Additional public catalog regions
- Stable Markdown, JSON, CSV, and SARIF reports

## Reliability

- Signed and checksummed public catalog releases
- Catalog schema validation and compatibility checks
- More real Terragrunt plan fixtures
- Multiple shallow Terragrunt includes and explicit local remote-source mappings ✅
- Deep/no-merge includes, dependency outputs and verified remote module provenance
- Independent pricing and lifecycle evidence before any model is labeled fully verified
- Plan-secret and secret-redaction tests
- Static root-module literal provider and resource region resolution ✅
- Local module provider aliases and a conservative Terragrunt static subset ✅
- Broader dynamic expression, Terragrunt dependency and remote module resolution
- Performance tests for large plan directories

## Community

- Resource adapter contribution guide
- Good-first-issue labels
- Real-world plan fixture submissions
- Translation and documentation improvements

The project does not promise exact account spend. Supported costs are partial
unless all usage quantities are known. Unknown prices remain unset.

## Cost engine completion criteria

- Every resource in the targeted provider schema has an evidence-backed charge
  classification, or remains explicitly unknown with the missing evidence stated.
- Prioritize observed, high-impact resources and validate their individual
  charge components with independent prices, applicable configuration and
  lifecycle tests. A catalog match alone is not model verification.
- Unknown usage and unsupported dimensions remain visible across reports and CI;
  no unknown cost is silently treated as free.
- Realistic static Terragrunt and Terraform plan regressions, including multiple
  units and secret redaction, pass in CI. A single sample is not sufficient.
- Repeat for additional provider resources and regions; don't claim complete
  prices for every possible configuration.

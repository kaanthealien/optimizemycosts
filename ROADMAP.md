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
  and API Gateway HTTP usage scenarios in static `estimate` ✅
- Additional usage dimensions, shared account tiers and plan-based scenarios
- EKS standard-support cluster-hour scenario in static `estimate` ✅
- EKS extended support and plan review; WAF and Bedrock provider/model adapters
- Additional public catalog regions
- Stable Markdown, JSON, CSV, and SARIF reports

## Reliability

- Signed and checksummed public catalog releases
- Catalog schema validation and compatibility checks
- More real Terragrunt plan fixtures
- Plan-secret and secret-redaction tests
- Multi-provider region resolution
- Performance tests for large plan directories

## Community

- Resource adapter contribution guide
- Good-first-issue labels
- Real-world plan fixture submissions
- Translation and documentation improvements

The project does not promise exact account spend. Supported costs are partial
unless all usage quantities are known. Unknown prices remain unset.

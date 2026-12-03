# Changelog

## [Unreleased]

### Removed
- Live AWS Price List API pricing (`--pricing-source api`, `--profile`) and the boto3 dependency
- LLM token cost estimator (`llm` command) and the code scanner
- The tool is now fully static and local: no AWS credentials or API calls

### Added
- Verified Aurora model `aws_rds_cluster_instance`: provisioned Aurora MySQL and Aurora PostgreSQL instance
  hours, priced at the Standard or I/O-Optimized rate of the cluster the instance points to. The cluster
  is read from the same module (static) or from the configuration reference in the plan, including an
  unchanged instance whose cluster changes storage type. Serverless v2, Serverless v1, Limitless,
  legacy `aurora`, unknown storage types and unlinked clusters stay unknown. The bundled catalog now
  has `aurora_instance` and `aurora_instance_io_optimized` rows and the price evidence has two Aurora
  reference tables; the model review also covers the attributes of `aws_rds_cluster`
- The KMS, Secrets Manager, CloudWatch alarm and VPC endpoint models are priced in `scan-plan`; a
  gateway endpoint is no-direct-charge in plans
- Module outputs: `module.NAME.OUTPUT` resolves when the call is a single instance and the output is
  fully literal; any other output stays unresolved. Expression function `coalesce`; expressions that
  mix `each` with `var` or `local` resolve for `for_each` resources
- `scripts/verify_price_evidence.py --input-dir` reads already downloaded offer files
- Recommendation engine (`recommendations.py`) with `price`, `conditional` and `configuration` rules:
  RDS, ElastiCache and OpenSearch Graviton, EC2 current generation, Fargate ARM64, non-production
  Single-AZ RDS and single NAT gateway, S3/DynamoDB gateway endpoints, log retention, Lambda arm64
  and io1; alternatives are re-priced with the same model and shown only when cheaper. Reports
  include `recommendation_summary`
- Verified fixed-fee models: `aws_kms_key` (key-month), `aws_secretsmanager_secret` (secret-month),
  `aws_cloudwatch_metric_alarm` (standard or high-resolution single-metric alarm) and interface
  `aws_vpc_endpoint` (hours per subnet); gateway endpoints are no-direct-charge. The bundled catalog
  now includes the awskms, AWSSecretsManager and AmazonCloudWatch offers
- Expression functions `lookup` and `distinct`; a missing attribute of a resolved object makes `try()`
  fall back
- No-direct-charge families for S3 bucket settings, Lambda permissions/aliases/URLs/layers, SQS and
  SNS policies, EventBridge rules/targets and CloudWatch Logs resource policies; Lambda event source
  mappings only without provisioned pollers or metrics
- Usage-based unknowns (metric filters, flow logs, Route 53 records, S3 lifecycle/replication and
  similar) name the billed dimension instead of "not supported"
- Remote modules from the `terraform init` cache (`.terraform/modules/modules.json`, source and
  exact version checked), the Terragrunt cache (single matching `.terragrunt-cache` entry) and
  prefix entries in `--module-source-map` with `//subdirectory` and `?ref=`
- `scripts/corpus_coverage.py` measures static coverage over local example corpora
- Static Fargate pricing for `aws_ecs_service` from a same-module task definition
- `tostring()`/`tonumber()` of a resolved variable or local in static resolution
- Terragrunt: `deep`/`no_merge` include strategies, `skip = true` units, `inputs = local.x`,
  `get_terragrunt_dir()` sources, `merge`/`yamldecode`/`jsondecode(file(...))` locals (YAML/JSON
  inside the scanned root only) and `before_hook` directory copies (`cp -r <dir> .`)
- Static expression evaluator (`scanner/expressions.py`): conditions, arithmetic, negative numbers,
  list literals, `{for k, v in X : k => v if COND}` filters and `length keys values max min contains
  concat try tostring tonumber`; only the selected `?:` branch is evaluated, mixed-type comparisons and
  unresolved references stay unknown
- No-direct-charge families (VPC rules/ACLs, LB listeners/target groups, RDS/ElastiCache groups,
  Auto Scaling, CodeDeploy, KMS aliases, ECR policies, EFS mount targets/access points, SES
  identities), each with an AWS pricing page; Standard-tier SSM parameters and non-on-premises
  CodeDeploy deployment groups are free only when the configuration proves it

### Fixed
- `estimate` reads `AWS_REGION` / `AWS_DEFAULT_REGION` when `--region` is not given and reports the
  region source; an explicit `--region` is applied to unresolved provider regions as `user-assumed`
- Resources in regions outside the bundled catalog, and an unsupported `--region`, explain how to
  price them (`--pricing-source aws-regional` or `distributed`) instead of a generic catalog reason
- Dynamic blocks no longer block verified models when their label was reviewed as price-neutral
  (e.g. `timeouts`) or their `for_each` resolves to an empty collection
- HCL comments inside `locals` no longer abort a scan (`Duplicate local definition: __comments__`)
- `region = null` (AWS provider v6 modules) uses the provider region instead of being unknown
- No-direct-charge resources are no longer unknown when their count, for_each or region is unresolved

## [1.0.0] - 2026-11-24

### Added
- 🐳 Docker distribution via GitHub Container Registry (ghcr.io)
- 🔄 Automated Docker image publishing on releases
- 📝 CI/CD usage examples for GitHub Actions
- 🏗️ ECS/Fargate task CPU and memory pricing for Linux x86 and ARM
- 📊 ECS service desired-count scaling
- 🌍 Public catalog region configuration for six launch regions (eu-central-1, eu-west-1, us-east-1, us-west-2, ap-southeast-1, ap-northeast-1)
- 💰 Public IPv4 hourly pricing
- 📋 No-direct-charge resource handling
- ⚠️ Explicit unknown-cost findings for CloudWatch Logs usage
- 📄 Terminal, JSON, Markdown, CSV, and SARIF plan reports
- 🚦 `--fail-on-cost-increase` for CI cost gates
- 🧪 Synthetic Terragrunt-style demo plan
- ✅ Offline regression test using Terraform-generated mock Terragrunt plan
- 📚 PR cost review, CONTRIBUTING, ROADMAP, and SECURITY documentation

### Changed
- 🔧 Corrected Fargate plan estimates to price running ECS services, not task definitions
- 🏷️ Generalized data-handling findings and labels to privacy/compliance terminology

### Included
- 📦 Bundled regional compute, database, cache, storage, NAT, Fargate, and public IPv4 prices for all six configured regions

## Unreleased

### Added
- Resource coverage includes conservative cost classifications and pricing evidence for an initial priority slice.
- Additional resource classifications link AWS pricing to provider 6.73.0 resource descriptions.
- Schema candidate discovery groups resources by offer candidate and current coverage for bulk review.

- Offline provider-schema resource coverage report with separate static and plan support and conservative validation labels.
- Usage-rule audits expose matching product dimensions and detect usage-type drift between new snapshots.
- Synthetic multi-unit Terragrunt regression covering unknown usage and generated-directory exclusion.
- CI wheel, coverage, lint and rootless read-only Docker smoke checks.
- Multiple shallow Terragrunt includes and explicit exact remote-source to local-directory mappings.
- Catalog audit failure reason codes distinguish usage-type and product-filter misses.
- `cost_completeness` in `estimate` and `scan-plan` JSON separates the known subtotal from unknown resources; Markdown, CSV (`pricing_status`), SARIF and the PR comment show unknowns and state that cost gates evaluate known increases only.
- Audit mismatches carry catalog diagnostics (version, location kind, families, usage types, same-suffix alternatives) and an evidence-bound `root_cause`; unexplained rows are `unclassified`.

- `aws_nat_gateway`, `aws_eip`, `aws_ebs_volume` and `aws_lb` can be `verified` when documentation, schema-attribute review, the provider version and an independent raw-offer price reference all pass; usage-based and external components are listed as excluded.
- `catalog resource-coverage --lock-file` reads the provider version from `.terraform.lock.hcl` and records its source.
- Static `estimate` prices `aws_eip`; plan and static paths share the same price guards.
- Athena PySpark engine version 3 usage is priced only in the documented regions.
- `--assume-os linux|none` and a reported operating-system assumption in every report (`cost_completeness.assumptions`).
- EC2, RDS (MySQL, PostgreSQL, MariaDB), ElastiCache replication groups, Redshift and OpenSearch can be `verified`, backed by full independent reference tables and a shared guard table.
- OpenSearch prices dedicated main nodes with the data nodes; warm and coordinator nodes make the domain unknown.
### Fixed
- The bundled catalog had no RDS Multi-AZ rows and 531 duplicate ElastiCache keys (Outposts, Extended Support and SyncDurability products); both are rebuilt.
- Plan pricing priced Dedicated, Spot, Windows and Local Zone EC2 instances at the shared Linux rate.
- Common real plans were left unknown: RDS without `multi_az`, Redis without `engine`, Redshift with only `number_of_nodes`, and cluster-mode ElastiCache (the provider 6 arguments `num_node_groups` and `replicas_per_node_group` were not read).
- `unresolved` `multi_az` strings are no longer treated as Multi-AZ; Memcached is no longer priced as a replication group.
- ALB/NLB: `minimum_load_balancer_capacity`, `ipam_pools` and `customer_owned_ipv4_pool` make the price unknown; an omitted `load_balancer_type` is `application` only when the configuration proves it was omitted.
- Plan pricing ignored a resource-level `region` argument and priced those resources in the provider region.
- NAT Gateway selection no longer merges Regional, Transit Gateway and Cloud WAN variants and reports the zonal SKU; Public IPv4 reports the in-use SKU and requires an equal idle rate.
- Zonal NAT gateways in real plans were left unknown because the plan reports the unset computed `availability_mode` as unknown; the documented provider defaults now apply when the configuration provably omits the arguments.
- EIP default-pool detection resolves count/for_each addresses and no longer defaults when the configuration record is missing.
- EBS: gp3 baseline is applied only when the performance arguments are provably omitted; `outpost_arn`, `volume_initialization_rate`, Local Zone placement, non-integer sizes and case variants are unknown instead of priced.
- `aws_iam_*` prefixes and `aws_autoscaling_group` are no longer treated as zero cost; only explicitly reviewed IAM types are no-direct-charge.
- `estimate` no longer aborts when a usage rule has no matching catalog product; that resource is reported unknown.
- VPC Flow Logs plan and static estimates no longer report usage-dependent log charges as zero.
- Do not use or disclose masked EBS plan pricing attributes.
- Include bundled declarative specs when building the Docker image.
- Do not apply a single zonal NAT Gateway hourly price to regional, private or unknown configurations.

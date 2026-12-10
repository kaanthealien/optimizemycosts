# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

## [1.1.0] - 2026-12-10

### Added
- **Official GitHub Action (`uses: kaanthealien/optimizemycosts@v1`):** Marketplace-ready composite action (`action.yml`, `action/run.py`) with sticky PR comments (`<!-- optimizemycosts:sticky-comment:<tag> -->`), GitHub Actions Job Summary, structured workflow outputs (`monthly-change-usd`, `monthly-subtotal-usd`, `priced-count`, `unknown-count`, `is-complete`, `report-path`), and support for both `plan` (`scan-plan`) and static `path` (`estimate`) modes.
- Zero-trust container execution by default (`--network none --read-only` with read-only workspace mount) and `comment-tag` support for monorepo/matrix PR workflows.

## [1.0.1] - 2026-12-09

### Improved
- Surface `--fetch` hint prominently in terminal reports when unbundled regions or services are encountered in default zero-network mode (`#26`).
- Simplified README quickstart, added PyPI/Homebrew installation methods and common flags reference, and refreshed `CONTRIBUTING.md` and `ROADMAP.md`.

## [1.0.0] - 2026-12-09

First public stable release of OptimizeMyCosts — a local, zero-network-by-default CLI for evidence-backed AWS cost estimation on Terraform and Terragrunt configurations and plans.

### Added
- **Zero-network-by-default & hybrid OCI catalog pricing:** Bundled 6-region AWS catalog (`eu-central-1`, `eu-west-1`, `us-east-1`, `us-west-2`, `ap-southeast-1`, `ap-northeast-1`) with optional on-demand OCI shard fetches from GHCR (`--fetch` or interactive TTY consent) and local caching for full `--offline` repeatability.
- **26 verified AWS cost models** (plus plan-only ECS Fargate and static EKS cluster models) backed by raw AWS Price List offer files, shared argument guards (`pricing/price_guards.py`), and documented provider defaults (`pricing/provider_defaults.py`):
  - Compute & containers: EC2 (`aws_instance`), ECS/Fargate (`aws_ecs_service`), EKS cluster (`aws_eks_cluster`), EBS (`aws_ebs_volume`).
  - Databases & analytics: RDS (`aws_db_instance` for MySQL, PostgreSQL, MariaDB), Aurora (`aws_rds_cluster_instance` Standard & I/O-Optimized), ElastiCache replication groups & clusters, Redshift, OpenSearch, DynamoDB, Amazon MQ.
  - Networking & security: NAT Gateway, Elastic IP / Public IPv4, ALB/NLB (`aws_lb`), VPC Interface Endpoints (`aws_vpc_endpoint`), Route 53, WAF, KMS keys (`aws_kms_key`), Secrets Manager (`aws_secretsmanager_secret`), CloudWatch alarms (`aws_cloudwatch_metric_alarm`).
- **Recommendation engine (`recommendations.py`):** Price, conditional, and configuration rules (Graviton/ARM64 for EC2, RDS, ElastiCache, OpenSearch, Fargate, Lambda; non-production Single-AZ RDS & single NAT gateway; S3/DynamoDB gateway endpoints; log retention; `io1` -> `gp3`) re-priced with the same models and shown only when cheaper (`recommendation_summary`).
- **Static HCL & Terragrunt resolution:** Static expression evaluator (`?:`, arithmetic, `for` filters, `length`, `keys`, `values`, `max`, `min`, `contains`, `concat`, `try`, `coalesce`, `lookup`, `distinct`, `tostring`, `tonumber`), module outputs, remote modules from `.terraform/modules/modules.json` and `.terragrunt-cache`, `--module-source-map`, and Terragrunt `deep`/`no_merge` includes, `skip = true`, `yamldecode`/`jsondecode(file(...))`, and `before_hook` copies.
- **Explicit cost completeness & conservative classifications:** `cost_completeness` separates known subtotals from unknown resources across Terminal, JSON, Markdown, CSV, SARIF, and PR comment outputs; documented no-direct-charge families and usage-based unknowns name their billed dimension instead of reporting zero.
- **CI/CD & distribution:** `--fail-on-cost-increase` cost gates, `--assume-os linux|none`, rootless read-only Docker image (`ghcr.io`), PyPI Trusted Publishing (OIDC) workflow, and offline provider-schema coverage & price-evidence verification scripts.

### Fixed
- Region resolution reads `AWS_REGION` / `AWS_DEFAULT_REGION`, handles `region = null` (AWS provider v6), respects resource-level `region`, and explains how to price unbundled regions (`--fetch` / `distributed` / `aws-regional`).
- Dynamic blocks with price-neutral labels (e.g. `timeouts`) or empty `for_each` collections, and HCL comments inside `locals`, no longer block verified models or abort scans.
- Plan and static pricing accurately guard Dedicated/Spot/Windows/Local Zone EC2, Multi-AZ RDS, cluster-mode ElastiCache, zonal vs. regional NAT Gateways, gp3 baseline EBS, and masked plan attributes.
- Bundled declarative `specs` are included in both Python wheels/sdists and Docker images.

### Removed
- Live AWS Price List API pricing (`--pricing-source api`, `--profile`) and the `boto3` dependency.
- LLM token cost estimator (`llm` command) and code scanner; the CLI is now strictly local and credential-free.

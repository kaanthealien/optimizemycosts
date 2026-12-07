<p align="center">
  <img src="assets/logo.svg" alt="OptimizeMyCosts Logo" width="400">
</p>

<hr>

<p align="center"><strong>English</strong> · <a href="./README.tr.md">Türkçe</a></p>

<p align="center">
  <a href="https://github.com/kaanthealien/optimizemycosts/releases"><img src="https://img.shields.io/github/v/release/kaanthealien/optimizemycosts?logo=github&label=release" alt="Release"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/pkgs/container/optimizemycosts"><img src="https://img.shields.io/badge/docker-ghcr.io-2496ED?logo=docker&logoColor=white" alt="Docker"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml"><img src="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white" alt="Python"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="License"></a>
  <a href="./SECURITY.md"><img src="https://img.shields.io/badge/security-local--first%20%2F%20zero--trust-blueviolet.svg" alt="Zero-Trust"></a>
  <a href="https://astral.sh/"><img src="https://img.shields.io/badge/managed%20by-uv-DE5FE9.svg?logo=astral&logoColor=white" alt="uv"></a>
  <a href="./CONTRIBUTING.md"><img src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg" alt="PRs Welcome"></a>
</p>

<p align="center">
  <strong>Evidence-backed AWS cost estimation for Terraform and Terragrunt — local analysis, zero-trust, and honest about unknowns.</strong><br>
  Runs offline with the bundled catalog (optional <code>aws-regional</code> / <code>distributed</code> sources fetch price data only) — no AWS credentials, API keys, or fake <code>$0</code> totals.
</p>

<p align="center">
  <img src="assets/demo.gif" alt="OptimizeMyCosts Terminal Demo" width="900">
</p>

---

## Why OptimizeMyCosts?

- **Zero-trust & local-first:** Runs completely offline with a bundled AWS price catalog. Never executes `terraform apply`, never needs AWS credentials, and never sends your HCL or plan JSON to an external service.
- **Evidence-backed, never fake `$0`:** Every one of the **26 verified AWS resource models** is cross-checked against independent raw AWS Price List offer files (`price-evidence.json`) with SKU provenance. Unmodeled, dynamic, or usage-based costs are reported explicitly as `unknown` with exact reasons and a `cost_completeness` breakdown.
- **Fast static + exact plan analysis:** `estimate` scans Terraform modules and nested Terragrunt units without running Terraform (~0.23s for 100 units); `scan-plan` diffs `terraform show -json` plans in pull requests with `--fail-on-cost-increase`.
- **Verified savings recommendations:** Re-prices concrete alternatives (Graviton, current-gen EC2, `gp2 → gp3`, Fargate ARM64, non-prod Single-AZ/NAT) using the same catalog and surfaces Terminal, JSON, Markdown, CSV, and SARIF reports.

---

## Quick start

### Option 1: Docker (CI/CD & zero-install)

```bash
docker pull ghcr.io/kaanthealien/optimizemycosts:latest

# Review a Terraform plan JSON (read-only, non-root, offline)
docker run --rm --network none --read-only \
  -v "$(pwd):/workspace:ro" \
  ghcr.io/kaanthealien/optimizemycosts:latest \
  scan-plan /workspace/plan.json --offline
```

### Option 2: Python + uv

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/kaanthealien/optimizemycosts.git
cd optimizemycosts
uv sync --extra dev --extra catalog-build

# Scan a sample plan offline
uv run optimizemycosts scan-plan examples/terraform-plan.json --offline

# Or estimate Terraform/Terragrunt HCL directly without running Terraform
uv run optimizemycosts estimate examples/ --offline
```

---

## Core workflows

### 1. Review Terraform & Terragrunt plans (`scan-plan`)

Generate a plan JSON with your normal workflow (`terraform plan -out=tfplan && terraform show -json tfplan > plan.json`), then review cost deltas locally or in CI:

```bash
# Terminal summary
uv run optimizemycosts scan-plan plan.json --offline

# Multi-unit Terragrunt plans + CI cost gate + machine-readable output
uv run optimizemycosts scan-plan ./plans/ --offline \
  --format markdown \
  --fail-on-cost-increase 100
```

Supported output formats: terminal table (default), `--json`, `--format markdown`, `--format csv`, and `--format sarif`. Sensitive plan attributes (`before_sensitive` / `after_sensitive`) are never emitted.

> **Cost gate limit:** `--fail-on-cost-increase` evaluates **known modeled increases only**. `unknown` resources, excluded components, and manual scenarios are not counted, so a passing gate does not guarantee total spend stays below the threshold.

### 2. Static cost estimation without Terraform (`estimate`)

`estimate` parses local Terraform modules and Terragrunt unit trees (`terragrunt.hcl`, `include`, `locals`, `generate`, `.tfvars`, `for_each`, `.terraform/modules`, `.terragrunt-cache`, and `--module-source-map`) without invoking Terraform:

```bash
# Offline static estimate using the bundled 6-region catalog
uv run optimizemycosts estimate ./live --offline --region eu-central-1

# Compare priced components across regions
uv run optimizemycosts estimate ./terraform --offline \
  --compare-region us-east-1 --compare-region us-west-2

# Add illustrative usage scenarios (small | medium | large) for usage-based services
uv run optimizemycosts estimate ./terraform \
  --pricing-source aws-regional --usage-profile small

# Or pass exact per-resource usage quantities
uv run optimizemycosts estimate ./terraform \
  --pricing-source aws-regional --usage-file usage.json --json
```

Example `usage.json`:

```json
{
  "aws_s3_bucket.data": {"standard_storage_gb_month": 60000},
  "aws_lambda_function.worker": {"monthly_requests": 1000000, "monthly_duration_gb_seconds": 400000},
  "aws_cloudwatch_log_group.logs": {"standard_custom_ingested_gb": 100, "stored_gb_month": 200},
  "aws_flow_log.vpc": {"monthly_cloudwatch_ingested_gb": 50},
  "aws_dynamodb_table.data": {"monthly_read_request_units": 1000000, "monthly_write_request_units": 500000, "stored_gb_month": 50},
  "aws_sqs_queue.jobs": {"monthly_standard_request_units": 1000000}
}
```

> **Note:** Usage profiles (`--usage-profile`) are illustrative scenarios shown separately in `usage_profile` and are never added to the known fixed-cost subtotal. For remote modules in static scans, run `terraform init` / `terragrunt init` or pass `--module-source-map map.json`.

### 3. Cost optimization recommendations

`estimate` attaches evidence-backed recommendations to priced resources without altering the baseline estimate:

| Kind | Behavior | Examples |
|---|---|---|
| `price` | Re-priced with the same model and catalog; shown only when strictly cheaper | EC2, RDS, ElastiCache & OpenSearch Graviton; current-gen EC2 (`t2/m4/c4/r4`); `gp2 → gp3`; Fargate ARM64 |
| `conditional` | Priced the same way when non-production or architecture conditions hold | Single-AZ RDS & single NAT Gateway in `dev`/`staging`/`qa` units; Gateway vs. Interface VPC endpoints for S3/DynamoDB |
| `configuration` | Flags usage-dependent cost patterns without inventing dollar amounts | CloudWatch Log Groups without retention; `x86_64` Lambda functions; `io1` volumes |

### 4. Catalog engineering & pricing sources

OptimizeMyCosts never calls the authenticated AWS Pricing API or sends your IaC to a third-party pricing server. Instead, its pricing engine is built on three composable layers:

| Source (`--pricing-source`) | How it works | Best for |
|---|---|---|
| `public` *(default)* | Bundled, SHA-256 checked 6-region catalog (`us-east-1`, `us-west-2`, `eu-west-1`, `eu-central-1`, `ap-southeast-1`, `ap-northeast-1`) | Instant offline CI & local runs |
| `aws-regional` | Streams only the needed public AWS Price List JSON per service/region (zero credentials) and indexes it into local SQLite | Any AWS region & usage-based models |
| `distributed` | Fetches only the required SHA-256 verified SQLite shards on demand from an HTTP(S) directory or OCI registry (`--catalog-url` / `OPTIMIZEMYCOSTS_CATALOG_URL`) | Fast, shared team/CI catalogs without hitting AWS |

**How the catalog & evidence pipeline works:**
- **Content-addressed SQLite shards:** `catalog preload` indexes raw AWS offers into per-service/per-region SQLite databases (reusing unchanged versions). `catalog export` and `catalog prepare-oci` package them into content-addressed HTTP(S) or OCI image layouts (one artifact manifest per service, one SQLite blob per region).
- **Selective, verifiable pulls:** Clients cache the root manifest for 24h, fetch only the SQLite shards needed for the scanned resources, verify SHA-256 digests and SQLite metadata, and work completely `--offline` once cached. Missing or corrupt shards stay `unknown` — never a silent AWS fallback.
- **Independent 4-gate `verified` proof:** Every registered model is cross-checked by `scripts/verify_price_evidence.py` (an independent raw-offer streamer sharing no selection code with the estimator) against `price-evidence.json` and `price-evidence-tables.json.gz`, plus full `hashicorp/aws v6.74.0` schema attribute coverage.

```bash
# Preload regional offers into local SQLite cache (no AWS credentials)
uv run optimizemycosts catalog preload --service AmazonEC2 --service AmazonS3 --region eu-central-1

# Export cached SQLite shards for HTTP(S) or OCI distribution
uv run optimizemycosts catalog export "$HOME/omc-catalog-export"
uv run optimizemycosts catalog prepare-oci "$HOME/omc-catalog-oci" --service AmazonEC2 --region eu-central-1

# Consume a distributed HTTP(S) or OCI catalog (set OPTIMIZEMYCOSTS_GHCR_USERNAME & OPTIMIZEMYCOSTS_GHCR_TOKEN for private GHCR)
uv run optimizemycosts scan-plan plan.json --pricing-source distributed \
  --catalog-url oci+https://ghcr.io/<owner>/<catalog>:latest --json

# Audit every resource in your Terraform provider schema offline
uv run optimizemycosts catalog resource-coverage schema.json --provider-version 6.74.0
```

---

## CLI reference

### Top-level commands

| Command | Purpose |
|---|---|
| `optimizemycosts estimate PATH` | Static cost & recommendation estimate from local Terraform/Terragrunt HCL (no Terraform execution) |
| `optimizemycosts scan-plan PATH` | Cost delta review on `terraform show -json` plan files, with `--fail-on-cost-increase` and JSON/Markdown/CSV/SARIF outputs |
| `optimizemycosts scan PATH` | Static Terraform & Docker cost/risk findings scan |
| `optimizemycosts catalog ...` | Discover, inspect, verify, preload, and distribute AWS Price List catalogs |

### `catalog` subcommands

| Group | Subcommands | Purpose |
|---|---|---|
| **Inspect & Query** | `services`, `regions`, `prices`, `estimate`, `batch-estimate` | Discover AWS offer codes/regions, inspect raw SKUs and tiers, or run multi-region component scenarios |
| **Verify & Audit** | `resource-coverage`, `schema-candidates`, `inventory`, `audit-models`, `compare-model-audits` | Audit every resource in a Terraform provider schema against the 4 `verified` gates and check usage-model catalog compatibility offline |
| **Preload & Distribute** | `preload`, `export`, `export-oci`, `prepare-oci` | Build local SQLite caches and content-addressed HTTP(S) or OCI registry catalog layouts |

---

## AWS pricing coverage

### 26 verified fixed & provisioned models

Every model below passes four automated verification gates (`catalog resource-coverage`): cited AWS documentation, full provider-schema attribute review (`hashicorp/aws v6.74.0`), independent raw AWS offer price/SKU verification, and explicit excluded-component reporting.

| Family | Supported Terraform resources |
|---|---|
| **Compute & Containers** | `aws_instance`, `aws_autoscaling_group` *(static, via `aws_launch_template`)*, `aws_ecs_service` *(Fargate)*, `aws_eks_cluster` *(scenario)* |
| **Databases & Caching** | `aws_db_instance` *(MySQL/PostgreSQL/MariaDB)*, `aws_rds_cluster_instance` *(Aurora)*, `aws_dynamodb_table` *(PROVISIONED RCU/WCU)*, `aws_elasticache_replication_group`, `aws_elasticache_cluster`, `aws_redshift_cluster`, `aws_opensearch_domain` |
| **Networking & DNS** | `aws_nat_gateway`, `aws_lb` *(ALB/NLB)*, `aws_eip`, `aws_vpc_endpoint` *(Interface/Gateway)*, `aws_vpn_connection`, `aws_ec2_transit_gateway_vpc_attachment`, `aws_route53_zone`, `aws_route53_health_check` *(Calculated/CloudWatch)*, `aws_route53profiles_profile` |
| **Messaging, Security & Observability** | `aws_mq_broker` *(ActiveMQ/RabbitMQ)*, `aws_wafv2_web_acl` *(REGIONAL/CLOUDFRONT)*, `aws_kms_key`, `aws_secretsmanager_secret`, `aws_cloudwatch_metric_alarm`, `aws_cloudwatch_composite_alarm`, `aws_cloudwatch_dashboard` |
| **Storage** | `aws_ebs_volume` *(gp2/gp3 + provisioned IOPS/throughput)* and inline EC2 block devices |

### 15 usage-based models (`--usage-file` / `--usage-profile`)

`aws_s3_bucket`, `aws_lambda_function`, `aws_cloudwatch_log_group`, `aws_flow_log`, `aws_ecr_repository`, `aws_apigatewayv2_api`, `aws_sqs_queue`, `aws_sns_topic`, `aws_dynamodb_table` *(PAY_PER_REQUEST)*, `aws_athena_workgroup`, `aws_kinesis_stream`, `aws_secretsmanager_secret` *(API calls)*, `aws_kms_key` *(requests)*, `aws_nat_gateway` *(data processed)*, `aws_lb` *(LCU)*.

- **No-direct-charge resources:** Documented configuration-only resources (VPC, subnet, security group, route table, IAM roles/policies, ECS cluster, etc.) are reported as `no-direct-charge` with AWS FAQ links.
- **Honest unknowns:** Unmodeled resources, unresolved expressions, and unpriced usage dimensions stay `unknown` and are broken down in `cost_completeness.unknown_breakdown` (`usage_based`, `remote_modules`, `unresolved`, `unsupported`). Free Tier and account-wide discounts are never silently assumed.

---

## Privacy & security

- **Read-only & non-mutating:** Never runs `terraform apply`, `destroy`, or state commands.
- **No data exfiltration:** Source files and plan JSONs are never uploaded. Docker runs as non-root (`UID 1001`) with `--network none --read-only`.
- **Sensitive field protection:** `before_sensitive` and `after_sensitive` plan values are stripped from all terminal, JSON, Markdown, CSV, and SARIF outputs.
- See [SECURITY.md](./SECURITY.md) for vulnerability reporting.

## Contributing & License

Contributions are welcome! Install dev dependencies with `uv sync --extra dev --extra catalog-build`, run the suite with `uv run pytest`, and see [CONTRIBUTING.md](./CONTRIBUTING.md), [CATALOG_SCHEMA.md](./CATALOG_SCHEMA.md), and [CHANGELOG.md](./CHANGELOG.md).

Licensed under [MIT](./LICENSE).

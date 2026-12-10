<p align="center">
  <img src="https://raw.githubusercontent.com/kaanthealien/optimizemycosts/main/assets/logo.svg" alt="OptimizeMyCosts Logo" width="400">
</p>

<p align="center"><strong>English</strong> · <a href="https://github.com/kaanthealien/optimizemycosts/blob/main/README.tr.md">Türkçe</a></p>

<p align="center">
  <a href="https://pypi.org/project/optimizemycosts/"><img src="https://img.shields.io/pypi/v/optimizemycosts?logo=pypi&logoColor=white" alt="PyPI"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/releases"><img src="https://img.shields.io/github/v/release/kaanthealien/optimizemycosts?logo=github&label=release" alt="Release"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/pkgs/container/optimizemycosts"><img src="https://img.shields.io/badge/docker-ghcr.io-2496ED?logo=docker&logoColor=white" alt="Docker"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml"><img src="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white" alt="Python"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="License"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/blob/main/SECURITY.md"><img src="https://img.shields.io/badge/runs-100%25%20offline-blueviolet.svg" alt="Runs offline"></a>
</p>

<h3 align="center">See what your Terraform change will cost on AWS — before you merge, without leaving your machine.</h3>

<p align="center">
  OptimizeMyCosts reads Terraform / Terragrunt code or plan JSON and prices AWS resources from a bundled, evidence-checked AWS price catalog.<br>
  <b>No AWS credentials. No API key. No SaaS. No network required.</b> And anything it cannot price is reported as <code>unknown</code> — never as a fake <code>$0</code>.
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/kaanthealien/optimizemycosts/main/assets/demo.gif" alt="OptimizeMyCosts Terminal Demo" width="900">
</p>

---

## Try it in 30 seconds

Run this inside any Terraform or Terragrunt directory — **zero network by default, no AWS account needed**:

```bash
# Instant run with uvx (no install)
uvx optimizemycosts estimate .

# Or install with Homebrew
brew install kaanthealien/tap/optimizemycosts
optimizemycosts estimate .
```

Prefer an air-gapped, read-only container?

```bash
docker run --rm --network none -v "$PWD:/workspace:ro" \
  ghcr.io/kaanthealien/optimizemycosts:latest estimate /workspace --offline
```

<details>
<summary><b>Example output</b> (abridged, from <a href="./examples/demo.tf"><code>examples/demo.tf</code></a>)</summary>

```text
 Resource                          USD/month   Status            What it tells you
 aws_instance.web_server              $35.04   partial           t4g.medium (Graviton) would save $7.01/mo
 aws_db_instance.app_database         $61.32   partial           db.t4g.medium would save $7.30/mo
 aws_ebs_volume.data                  $23.80   partial           gp3 instead of gp2 would save $4.76/mo
 aws_nat_gateway.public               $37.96   partial           hourly charge; data processing is usage-based
 aws_elasticache_cluster.sessions     $27.74   partial           2 × cache.t3.micro node-hours
 aws_dynamodb_table.orders             $8.10   partial           provisioned RCU/WCU hours
 aws_cloudwatch_log_group.app    usage-based   usage-based       no retention set → storage grows every month
 aws_iam_role.app_role                 $0.00   no-direct-charge  AWS pricing documentation linked

Known subtotal (modeled components only): $193.96/month · priced 6 · no direct charge 1 · unknown 1 (1 usage-based)
Recommendations: 4 · price-based savings up to $19.07/month · 1 usage-dependent
```

`partial` means only the listed components are priced (for example EC2 compute but not data transfer); each row says exactly what is excluded.

</details>

---

## Put the cost delta on every pull request

Add the official GitHub Action to post a **single sticky PR comment** (updated on each push) and optional cost gate — running inside a read-only, network-less container by default. Copy [`examples/github-actions-usage.yml`](./examples/github-actions-usage.yml) or add this step after `terraform show -json tfplan > plan.json`:

```yaml
- name: Cost impact
  uses: kaanthealien/optimizemycosts@v1
  with:
    plan: plan.json            # or `path: ./terraform` for static HCL (no terraform plan needed)
    fail-on-cost-increase: 100 # optional CI gate (USD/month)
```

*(Grant `pull-requests: write` on the job for sticky PR comments. For monorepos/matrices, pass a distinct `comment-tag` per folder.)*

The resulting PR comment looks like this (abridged, from [`examples/terraform-plan.json`](./examples/terraform-plan.json)):

> | Resource | Current USD/mo | Proposed USD/mo | Change USD/mo |
> |---|---:|---:|---:|
> | aws_instance.vpn | $7.88 | $15.77 | $+7.89 |
> | aws_nat_gateway.public | $0.00 | $37.96 | $+37.96 |
> | aws_elasticache_replication_group.app | $27.74 | $55.48 | $+27.74 |
> | aws_wafv2_web_acl.example | $0.00 | — | — |
> | *… (+4 more resources in full report)* | | | |
>
> **Known monthly change (modeled components only): $+74.78** · priced 4, no direct charge 2, unknown **2** · complete: **no**

`--fail-on-cost-increase` fails the job when the **known** monthly increase exceeds the threshold. Unknown resources are listed, not counted, so a passing gate is not a spending guarantee.

---

## Why OptimizeMyCosts?

| | |
|---|---|
| 🔒 **Fully local** | The AWS price catalog ships inside the package. Your HCL, plan JSON, and resource attributes never leave the machine; no account, API key, or pricing server is involved. |
| 🧾 **Honest totals** | Every resource gets a status: priced, `partial`, `usage-based`, `no-direct-charge`, or `unknown` with a reason. Unknown cost is never added as `$0`, and every report shows what the total does *not* include. |
| ✅ **Independently checked prices** | Model prices are compared against raw AWS Price List offer files by a separate script that shares no code with the estimator. A model is not `verified` until that check passes. |
| 🌲 **Terragrunt-native, no Terraform run** | `estimate` statically resolves modules, `count` / `for_each`, `locals`, `.tfvars`, Terragrunt `include` / `inputs` / `generate`, and nested unit trees (~0.23 s for 100 units). HCL is parsed, never executed. |
| 💡 **Savings you can act on** | Concrete alternatives (Graviton, current-gen EC2, `gp2 → gp3`, Fargate ARM64, Single-AZ / single NAT for non-prod) are re-priced with the same catalog and shown only when they are actually cheaper. |
| ⚙️ **Built for CI** | Terminal, JSON, Markdown, CSV, and SARIF output; a cost gate; a non-root, read-only, network-less Docker image. Sensitive plan values are never printed. |

---

## What it covers

Every AWS resource in your code or plan falls into exactly one bucket:

| Bucket | Count | What you get |
|---|---:|---|
| **Verified fixed / provisioned models** | 26 | A monthly price for the listed components (instance hours, storage GB, node hours…) |
| **Usage-based models** | 15 | Priced when you supply quantities (`--usage-file`) or pick an illustrative `--usage-profile`; shown separately, never added to the fixed subtotal |
| **No direct charge** | 223 | Configuration-only types (VPC, subnets, security groups, IAM roles, …) reported as `$0` with a link to the AWS page that says so |
| **Everything else** | — | `unknown`, with the resource address and the reason, broken down in `cost_completeness` |

> [!NOTE]
> **What "verified" means:** the model's listed price components (for example EC2 On-Demand Linux compute hours) match AWS's own Price List data and every provider-schema attribute has been reviewed. It does **not** mean the number equals your full AWS bill for that resource — data transfer, snapshots, licenses, and other excluded components are named in every report.

<details>
<summary><b>26 verified fixed &amp; provisioned models (+ 2 plan/scenario)</b></summary>

Each of the 26 verified models passes four automated gates (`catalog resource-coverage`): cited AWS documentation, full `hashicorp/aws v6.74.0` schema attribute review, independent raw-offer price/SKU verification, and explicit excluded-component reporting.

| Family | Terraform resources |
|---|---|
| **Compute & containers** | `aws_instance`, `aws_autoscaling_group` *(via `aws_launch_template`)*, `aws_ecs_service` *(Fargate, plan-only)*, `aws_eks_cluster` *(static scenario)* |
| **Databases & caching** | `aws_db_instance` *(MySQL/PostgreSQL/MariaDB)*, `aws_rds_cluster_instance` *(Aurora)*, `aws_dynamodb_table` *(PROVISIONED)*, `aws_elasticache_replication_group`, `aws_elasticache_cluster`, `aws_redshift_cluster`, `aws_opensearch_domain` |
| **Networking & DNS** | `aws_nat_gateway`, `aws_lb` *(ALB/NLB)*, `aws_eip`, `aws_vpc_endpoint` *(Interface/Gateway)*, `aws_vpn_connection`, `aws_ec2_transit_gateway_vpc_attachment`, `aws_route53_zone`, `aws_route53_health_check`, `aws_route53profiles_profile` |
| **Messaging, security & observability** | `aws_mq_broker`, `aws_wafv2_web_acl`, `aws_kms_key`, `aws_secretsmanager_secret`, `aws_cloudwatch_metric_alarm`, `aws_cloudwatch_composite_alarm`, `aws_cloudwatch_dashboard` |
| **Storage** | `aws_ebs_volume` *(gp2/gp3 + provisioned IOPS/throughput)* and inline EC2 block devices |

*(26 verified models in `model_validation.MODELS`, plus `aws_ecs_service` for Fargate plans and `aws_eks_cluster` as a static scenario.)*

</details>

<details>
<summary><b>15 usage-based models</b></summary>

`aws_s3_bucket`, `aws_lambda_function`, `aws_cloudwatch_log_group`, `aws_flow_log`, `aws_ecr_repository`, `aws_apigatewayv2_api`, `aws_sqs_queue`, `aws_sns_topic`, `aws_dynamodb_table` *(PAY_PER_REQUEST)*, `aws_athena_workgroup`, `aws_kinesis_stream`, `aws_secretsmanager_secret` *(API calls)*, `aws_kms_key` *(requests)*, `aws_nat_gateway` *(data processed)*, `aws_lb` *(LCU)*.

Some resources appear in both lists: the fixed part (e.g. NAT Gateway hours) is verified; the usage part (GB processed) needs quantities.

</details>

Free Tier, Savings Plans, Reserved Instances, and account-wide discounts are never assumed. The bundled catalog covers `us-east-1`, `us-west-2`, `eu-west-1`, `eu-central-1`, `ap-southeast-1`, and `ap-northeast-1`; [other regions](#pricing-sources) work on demand with `--fetch` (cached locally after first download).

---

## Install

| Method | Command |
|---|---|
| Homebrew | `brew install kaanthealien/tap/optimizemycosts` |
| uvx (no install) | `uvx optimizemycosts estimate . --offline` |
| pipx | `pipx install optimizemycosts` |
| pip | `pip install optimizemycosts` |
| Docker | `docker pull ghcr.io/kaanthealien/optimizemycosts:latest` |
| From source | `git clone https://github.com/kaanthealien/optimizemycosts.git && cd optimizemycosts && uv sync && uv run optimizemycosts --help` |

Requires Python 3.11+ for non-Docker installs.

---

## Usage

All commands are **zero-network by default** (using the bundled 6-region catalog and local cache). Add `--fetch` to download missing regions/services from the public OCI catalog, or `--offline` to guarantee zero prompts and zero network in CI.

### Static estimate — no plan, no Terraform (`estimate`)

```bash
# Default (zero network, uses bundled catalog + local cache)
optimizemycosts estimate ./live

# Set a fallback region, or fetch a region outside the bundled 6
optimizemycosts estimate ./live --region eu-north-1 --fetch

# Compare the same resources across regions
optimizemycosts estimate ./terraform --compare-region us-east-1 --compare-region us-west-2

# Price usage-based services (S3, Lambda, CloudWatch Logs…) with your own quantities
optimizemycosts estimate ./terraform --usage-file usage.json --fetch
```

<details>
<summary>Example <code>usage.json</code></summary>

```json
{
  "aws_s3_bucket.data": {"standard_storage_gb_month": 60000},
  "aws_lambda_function.worker": {"monthly_requests": 1000000, "monthly_duration_gb_seconds": 400000},
  "aws_cloudwatch_log_group.logs": {"standard_custom_ingested_gb": 100, "stored_gb_month": 200},
  "aws_dynamodb_table.data": {"monthly_read_request_units": 1000000, "monthly_write_request_units": 500000, "stored_gb_month": 50},
  "aws_sqs_queue.jobs": {"monthly_standard_request_units": 1000000}
}
```

Prefer rough numbers? `--usage-profile small|medium|large` adds illustrative scenarios, shown separately from the known subtotal.

</details>

Remote modules: run `terraform init` / `terragrunt init` first, or pass `--module-source-map map.json`.

### Plan review (`scan-plan`)

```bash
terraform plan -out=tfplan && terraform show -json tfplan > plan.json
optimizemycosts scan-plan plan.json

# A directory of Terragrunt plans, Markdown output, strict offline CI gate
optimizemycosts scan-plan ./plans/ --offline --format markdown --fail-on-cost-increase 100
```

Formats: terminal (default), `--json`, `--format markdown | csv | sarif`.

### Recommendations

| Kind | Behavior | Examples |
|---|---|---|
| `price` | Re-priced with the same model and catalog; shown only when cheaper | Graviton for EC2/RDS/ElastiCache/OpenSearch; `t2/m4/c4/r4` → current gen; `gp2 → gp3`; Fargate ARM64 |
| `conditional` | Priced, but only applies under a stated condition | Single-AZ RDS and single NAT in `dev`/`staging`/`qa`; Gateway vs. Interface VPC endpoints |
| `configuration` | Flags a cost pattern without inventing a dollar amount | Log groups without retention; `x86_64` Lambda; `io1` volumes |

---

## Pricing sources

`--offline` with the bundled catalog is the default and covers most use cases. Two optional sources download **public price data only** — your code is never sent anywhere:

| `--pricing-source` | How it works | Use it for |
|---|---|---|
| `public` *(default)* | Zero network by default — uses the bundled 6-region catalog and any locally cached OCI shards. If a region or service is missing, prompts interactively (`[y/N/a]`) or fetches automatically when `--fetch` is passed | Default local & CI runs |
| `distributed` | Pulls only the needed SHA-256-verified SQLite shards from the default GHCR OCI catalog or your own HTTP(S)/OCI mirror (`--catalog-url`) | Shared team / CI catalogs, usage-based models |
| `aws-regional` | Streams only the needed public AWS Price List files per service/region directly from AWS into a local cache | Direct AWS fetch without an OCI registry |

**Catalog freshness:** Pricing data across all AWS regions is automatically refreshed **weekly** from the official AWS Price List APIs and verified against raw AWS offer files. The pre-bundled catalog updates with each release, `--fetch` / `--pricing-source distributed` pull from the latest weekly build (with a 24-hour local manifest cache), and `--pricing-source aws-regional` queries AWS directly. Every report includes the catalog's checked-at timestamp.

<details>
<summary><b>Under the hood: catalog &amp; evidence pipeline</b></summary>

- **Content-addressed SQLite shards:** `catalog preload` indexes raw AWS offers into per-service/per-region SQLite databases. `catalog export` and `catalog prepare-oci` package them as HTTP(S) or OCI layouts (one artifact per service, one blob per region).
- **Selective, verifiable pulls:** clients cache the root manifest for 24 h, fetch only the shards the scan needs, verify digests and metadata, and work `--offline` once cached. A missing or corrupt shard stays `unknown` — there is no silent fallback.
- **Independent proof:** `scripts/verify_price_evidence.py` streams raw AWS offer files with its own selection code and writes `price-evidence.json`; the test suite fails if any registered model disagrees with it.

```bash
optimizemycosts catalog preload --service AmazonEC2 --service AmazonS3 --region eu-central-1
optimizemycosts catalog prepare-oci "$HOME/omc-catalog-oci" --service AmazonEC2 --region eu-central-1
optimizemycosts scan-plan plan.json --pricing-source distributed --catalog-url oci+https://ghcr.io/<owner>/<catalog>:latest

# Classify every resource type in your provider schema
optimizemycosts catalog resource-coverage schema.json --provider-version 6.74.0
```

See [CATALOG_SCHEMA.md](./CATALOG_SCHEMA.md) for the format.

</details>

---

## CLI reference

| Command | Purpose |
|---|---|
| `estimate PATH` | Static cost and recommendations from Terraform/Terragrunt HCL |
| `scan-plan PATH` | Cost delta of `terraform show -json` plans, with cost gate and JSON/Markdown/CSV/SARIF |
| `scan PATH` | Static Terraform and Docker cost/risk findings |
| `catalog …` | Inspect (`services`, `regions`, `prices`, `estimate`, `batch-estimate`), audit (`resource-coverage`, `schema-candidates`, `inventory`, `audit-models`, `compare-model-audits`), and distribute (`preload`, `export`, `export-oci`, `prepare-oci`) AWS price catalogs |

### Common flags

| Flag | What it does |
|---|---|
| `--region <aws-region>` | Fallback AWS region when not set in Terraform provider/resource |
| `--fetch` | Auto-download missing `(service, region)` price shards from the public GHCR OCI catalog and cache locally |
| `--offline` | Strict air-gapped mode — never prompts and never touches the network |
| `--compare-region <region>` | Compare the same Terraform directory across regions (repeatable) |
| `--usage-file <file.json>` | Supply monthly quantities for usage-based services (S3, Lambda, SQS…) |
| `--usage-profile small\|medium\|large` | Add illustrative usage-based scenarios (shown separately from known subtotal) |
| `--json` / `--format markdown\|csv\|sarif` | Output format for scripts, PR comments, spreadsheets, or security tools |
| `--fail-on-cost-increase <usd>` | Exit non-zero in CI if the known monthly increase exceeds `<usd>` (`scan-plan`) |
| `--assume-os linux\|none` | Whether EC2 instances with unknown OS default to Linux (`linux`) or stay unknown (`none`) |

Run `optimizemycosts <command> --help` for all options.

## Privacy & security

- **Read-only:** never runs `terraform apply`, `destroy`, or state commands; HCL is parsed, not evaluated.
- **Zero-trust by design — zero network by default, your code never leaves the machine:** Terraform HCL, plan JSON, variables, counts, and AWS credentials are never uploaded.
  - **Default mode (local-first):** makes **zero network calls** — even without `--offline`. Uses only the bundled 6-region catalog and any previously cached shards. If a region or service is missing, interactive terminals ask for explicit permission (`[y/N/a]`) before pulling that public, SHA-256-verified `(service, region)` shard from GHCR (only the requested service/region name is visible as HTTP metadata, never your code). Non-interactive / CI runs never prompt and require `--fetch` to download.
  - **Strict air-gapped (`--offline` or `docker --network none`):** never prompts and never touches the network.
  - **Self-hosted mirror (`--catalog-url`):** teams with strict egress rules can host their own internal HTTP(S) or OCI catalog mirror and never contact GHCR or AWS.
- **Hardened container:** runs as non-root (UID 1001) and works with `--network none --read-only`.
- **Sensitive values stay hidden:** `before_sensitive` / `after_sensitive` plan values are stripped from every output format.
- Report vulnerabilities via [SECURITY.md](./SECURITY.md).

## Contributing

The fastest way to help is a new resource model or usage dimension — see the [good first issues](https://github.com/kaanthealien/optimizemycosts/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22), the [ROADMAP](./ROADMAP.md), and [CONTRIBUTING.md](./CONTRIBUTING.md) for how models are verified.

```bash
uv sync --extra dev --extra catalog-build
uv run pytest
```

If OptimizeMyCosts saved you a surprise on your AWS bill, a ⭐ helps others find it.

Licensed under [MIT](./LICENSE) · [CHANGELOG](./CHANGELOG.md)

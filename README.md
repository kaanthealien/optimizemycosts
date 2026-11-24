<p align="center">
  <img src="assets/logo.svg" alt="OptimizeMyCosts Logo" width="400">
</p>

<hr>

<p align="center"><strong>English</strong> · <a href="./README.tr.md">Türkçe</a></p>

<p align="center">
  <a href="https://github.com/kaanthealien/optimizemycosts/releases"><img src="https://img.shields.io/github/v/release/kaanthealien/optimizemycosts?logo=github&label=release" alt="Release"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/pkgs/container/optimizemycosts"><img src="https://ghcr-badge.egpl.dev/kaanthealien/optimizemycosts/latest_tag?color=%2344cc11&ignore=latest&label=docker&trim=" alt="Docker"></a>
  <a href="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml"><img src="https://github.com/kaanthealien/optimizemycosts/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white" alt="Python"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="License"></a>
  <a href="#"><img src="https://img.shields.io/badge/security-local--first%20%2F%20zero--trust-blueviolet.svg" alt="Zero-Trust"></a>
  <a href="https://astral.sh/"><img src="https://img.shields.io/badge/managed%20by-uv-DE5FE9.svg?logo=astral&logoColor=white" alt="uv"></a>
  <a href="./CONTRIBUTING.md"><img src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg" alt="PRs Welcome"></a>
</p>

<p align="center">
  <strong>Review Terraform and Terragrunt changes for AWS cost impact before they are applied.</strong><br>
  A local-first, zero-trust CLI that estimates cloud costs and catches misconfigurations early.
</p>

<p align="center">
  <img src="assets/demo.gif" alt="OptimizeMyCosts Terminal Demo" width="900">
</p>



OptimizeMyCosts is a local-first CLI that estimates supported infrastructure
costs and flags selected cost, secret-handling, and privacy risks in IaC and AI
application code.

It does not create plans, change infrastructure, or claim to calculate your
actual AWS bill. Unknown costs stay unknown.

## What it does

- Reviews local `terraform show -json` plans, including plans from multiple
  Terragrunt units.
- Estimates supported AWS On-Demand and fixed-rate components, with catalog
  provenance and explicit assumptions.
- Reports unsupported resources and usage-based costs that cannot be derived
  from a plan instead of silently treating them as free.
- Scans Terraform, Docker, and application code for selected cost opportunities,
  hardcoded credentials, and external LLM data-handling risks.
- Produces terminal, JSON, Markdown, CSV, and SARIF reports.
- Runs locally without sending source files or plan JSON to a pricing provider.

## Quick start

### Option 1: Docker (Recommended for CI/CD)

No installation required. Just run:

```bash
# Pull pre-built image
docker pull ghcr.io/kaanthealien/optimizemycosts:latest

# Scan your Terraform plan
docker run --rm \
  -v "$(pwd):/workspace:ro" \
  ghcr.io/kaanthealien/optimizemycosts:latest \
  scan-plan /workspace/plan.json --pricing-source public
```

**Security:** Workspace is mounted read-only. The container runs as an unprivileged user and never modifies your files.

### Option 2: Python + uv

**Requirements:** Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/kaanthealien/optimizemycosts.git
cd optimizemycosts
uv sync --extra dev --extra catalog-build
uv run optimizemycosts scan-plan examples/terraform-plan.json \
  --pricing-source public
```

The included plan is synthetic. It has no credentials or personal data and
does not create or modify infrastructure.

## Review a Terraform or Terragrunt plan

Create a plan with your normal Terraform or Terragrunt workflow. For Terraform:

```bash
terraform plan -out=tfplan
terraform show -json tfplan > plan.json
```

Then review it locally:

```bash
uv run optimizemycosts scan-plan plan.json \
  --region eu-central-1 \
  --pricing-source public
```

Pass several plan files or a directory containing per-unit plan JSON files:

```bash
uv run optimizemycosts scan-plan live/ \
  --pricing-source public \
  --format markdown
```

`scan-plan` only reads existing JSON plans; it never runs `plan` or `apply`.
When scanning a directory, Terraform, Terragrunt, Git, and dependency cache
directories are excluded.

### Machine-readable reports and CI

```bash
uv run optimizemycosts scan-plan live/ \
  --pricing-source public \
  --format sarif \
  --fail-on-cost-increase 100
```

Available formats: `terminal`, `json`, `markdown`, `csv`, and `sarif`.
`--fail-on-cost-increase` exits with status 1 when known monthly increases meet
the specified USD threshold; unknown costs are not included as zero.

The optional [plan review workflow](./.github/workflows/plan-review.yml) scans
plan JSON files present in a pull request and posts a summary comment. GitHub
Actions will process those files, so do not commit plans containing credentials,
secrets, personal data, or other sensitive values.

### Docker in CI/CD pipelines

Pre-built Docker images make integration simple:

```yaml
# .github/workflows/terraform-cost-check.yml
- name: Check Terraform costs
  run: |
    docker run --rm \
      -v ${{ github.workspace }}:/workspace:ro \
      ghcr.io/kaanthealien/optimizemycosts:latest \
      scan-plan /workspace/plan.json \
      --pricing-source public \
      --fail-on-cost-increase 100
```

See [examples/github-actions-usage.yml](./examples/github-actions-usage.yml) for a complete workflow example.

## Scan source code

Scan a project for supported Terraform, Docker, and application-code findings:

```bash
uv run optimizemycosts scan . \
  --scanners terraform,docker,code \
  --pricing-source public
```

The code scanner checks selected model choices, hardcoded credentials, and
external LLM usage. It cannot determine runtime prompt contents, provider
processing locations, or legal compliance; review findings in the context of
your application and provider configuration.

For a simple token-usage cost simulation:

```bash
uv run optimizemycosts llm --model gpt-4o --daily 100
```

This is a reference-price estimate, not a connection to an LLM provider.

## AWS pricing coverage

The bundled public catalog includes supported price components for all six
regions below. It is built from official AWS public offer files and requires no
AWS credentials:

`eu-central-1` · `eu-west-1` · `us-east-1` · `us-west-2` ·
`ap-southeast-1` · `ap-northeast-1`

| Terraform resource | Current coverage |
|---|---|
| `aws_instance` | Linux/Shared On-Demand compute; selected Graviton alternatives |
| `aws_db_instance` | Supported MySQL, PostgreSQL, and MariaDB On-Demand instance rates |
| `aws_elasticache_replication_group` | Redis, Memcached, and Valkey node-hours |
| `aws_ecs_service` | Linux Fargate CPU and memory × planned desired count |
| `aws_ecs_task_definition` | No direct charge; task CPU and memory inform linked service estimates |
| `aws_ebs_volume` and inline EC2 volumes | gp2/gp3 storage |
| `aws_nat_gateway` | Fixed hourly component; data processing is not estimated |
| `aws_eip` | AWS-owned public IPv4 hourly charge; BYOIP and custom pools are not guessed |
| `aws_cloudwatch_log_group` | Flagged as usage-based and unknown without log volume |
| VPC, subnet, route, security group, internet gateway, ECS cluster, IAM, and selected supporting resources | Direct resource charge is reported as none; related service and usage charges remain separate |

This is a partial coverage list, not a claim that every AWS resource or cost
dimension is supported. Unsupported resources are reported explicitly.

## Pricing sources and estimate limits

- `--pricing-source public` uses the bundled catalog, refreshes it from the
  public catalog over HTTPS when needed, and caches it locally for 24 hours.
  No AWS account credentials are required.
- `--pricing-source api` queries the authenticated AWS Price List API.
- `--pricing-source none` performs a structural scan without prices.

Recurring hourly components use a **730-hour month** assumption where applicable.
Reports include available price provenance, such as SKU and catalog date.
Estimates are not actual account spend and may exclude discounts, Savings Plans,
Reserved Instances, taxes, data transfer, request volume, storage growth,
autoscaling, backups, and other usage-based charges. A missing estimate means
unknown, not free.

## Privacy and security

Local scans do not upload source code or plan JSON to OptimizeMyCosts. Public
pricing mode requests AWS's public price catalog; API mode sends pricing queries
to AWS using your configured credentials. The optional GitHub workflow runs
inside GitHub Actions and processes plan files committed to the pull request.

Treat plan JSON as potentially sensitive. Inspect and sanitize it before
committing, sharing, or attaching it to an issue. See the [security policy](./SECURITY.md)
to report a vulnerability.

## Contributing

Contributions are welcome. Before opening a pull request:

1. Install development dependencies with `uv sync --extra dev --extra catalog-build`.
2. Run the tests with `uv run pytest`.
3. For a resource adapter, add fixtures for create, update, and delete behavior.
4. Record pricing assumptions and provenance; keep unavailable prices unset.
5. Update the documented coverage when behavior changes.

The generated Terragrunt plan fixture is synthetic and its regression test runs
without Terraform, AWS credentials, or network access. Read the
[contribution guide](./CONTRIBUTING.md), [roadmap](./ROADMAP.md), and
[catalog schema](./CATALOG_SCHEMA.md).

## Project status

OptimizeMyCosts is in active early development. Treat findings as decision
support: verify assumptions and AWS pricing before making infrastructure
changes. See the [changelog](./CHANGELOG.md) for recent updates.

## License

[MIT](./LICENSE)

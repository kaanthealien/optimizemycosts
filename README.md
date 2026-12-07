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

For an initial cost inventory without a Terraform plan:

```bash
uv run optimizemycosts estimate examples/ --offline --json
```

`estimate` reads local Terraform modules and Terragrunt units without executing
Terraform or Terragrunt. For example, `estimate ./live --offline` discovers
local `terragrunt.hcl` units below `live`, skipping tool caches. It resolves
local `./` or `../` sources, or Terraform files in the unit directory when no
Terraform block exists in the unit or its include. It resolves variable defaults and inputs, simple `var` and
`local` references, literal module counts and map `for_each` values, provider
aliases, and multiple shallow Terragrunt parent includes, in order, followed by
child input overrides. Literal map `for_each`
resources are expanded too. Root automatic `.tfvars` files are read; environment
variables, explicitly supplied variable files, state and workspaces are not, so
defaults may be overridden in a real run. A limited literal Terragrunt
`generate` block is supported when its target does not collide. Dynamic expressions,
deep/no-merge includes, merging multiple inherited generate blocks, extra arguments, Terraform JSON and
override files, unit-local Terraform files copied over a different source, and
unsupported generation are not evaluated; affected results remain unknown.
Literal expressions (conditions, `length`, `max`, `try`, identity `for` filters and similar
pure functions), deep/no-merge includes, `skip`, YAML/JSON locals read inside the scanned
root and `before_hook` directory copies are resolved; anything else stays unknown.
Terragrunt dependency outputs are not resolved. Root Terraform
and nested Terragrunt configurations, when both exist, are reported separately.

Remote modules are read locally, never downloaded, in this order:

1. **Terraform module cache.** After `terraform init` (or `terraform get`, which needs no
   credentials or providers), `.terraform/modules/modules.json` maps each module call to its
   installed copy. The recorded source must match the configuration, and an exact `version`
   pin must match the installed version; otherwise the module stays unknown.
2. **Terragrunt cache.** For units with a remote `terraform.source`, the downloaded working
   directory under the unit's `.terragrunt-cache` is used when exactly one entry matches;
   several entries are reported as ambiguous.
3. **Explicit source map** (`--module-source-map path/to/map.json`, paths relative to the JSON
   file). Keys are either an exact source or a repository/registry prefix; a `//subdirectory`
   and `?ref=` are applied to a prefix:

```json
{
  "git::https://github.com/acme/terraform-modules.git": "../terraform-modules",
  "acme/eks/aws": "../terraform-aws-eks"
}
```

Caches reflect the last init and may be older than the configuration; mapped copies are not
checked against the ref or version constraint. Reports say which source was used.

It currently prices the EC2 Linux shared-tenancy On-Demand compute and public zonal NAT Gateway fixed-hour
components, plus RDS instance, EBS storage, and regional ALB/NLB fixed-hour
components, for literal resources and counts. EKS standard-support cluster
hours are shown as a scenario, not a determination of the cluster's current
support status. Redshift provisioned single-AZ compute-node hours are partial;
the node type, cluster type, `multi_az = false`, and multi-node count must be
literal. Snapshot restores are not resolved.
OpenSearch estimates only data-node hours when `instance_type` and
`instance_count` are literal; dedicated main, warm and coordinator nodes,
storage and extended support remain unpriced.
RDS requires a literal supported engine, class, and `multi_az`;
gp3 requires explicit baseline IOPS and throughput. An `aws_lb` must specify a literal `load_balancer_type`
of `application` or `network`. Other AWS resources, dynamic
counts and unresolved expressions are reported as unknown;
dedicated or unresolved EC2 tenancy, EC2 instance market options, and EKS
Outposts clusters are also unknown. A literal
resource `region` takes precedence over a resolved AWS provider
region, including a named provider alias. If no default provider region is
specified, a region is assumed, in this order: `--region`, then `AWS_REGION` or
`AWS_DEFAULT_REGION` (as Terraform does), then `eu-central-1`; the report states which
(`region_assumption_source`: `cli`, `environment` or `default`). A provider region that is
configured but cannot be resolved (for example `region = var.region` with no value) stays
unknown unless `--region` is given explicitly; it is then applied and reported as
`user-assumed`. Unresolved provider references are not guessed. Each result includes
`region_source` (`resource`, `provider`, `assumed` or `user-assumed`).

The bundled catalog covers six regions. A resource in another region is reported as
unknown with that reason; `--pricing-source aws-regional` downloads the public AWS price
files for the regions and services in use (no credentials, no code sent) and caches them for
`--offline` runs, and `--pricing-source distributed` reads only the needed shards from a
published catalog. Even priced resources are partial: storage,
traffic, and other charges may be missing. The report includes a
`cost_completeness` block with a known subtotal of the modeled components only,
the counts of priced, no-direct-charge and unknown resources, the unknown
addresses and `is_complete`. The subtotal is never a full total while any
resource is unknown. A missing catalog product for a usage rule marks only that
resource unknown. `scan-plan` reports the same block for known monthly change,
and `--fail-on-cost-increase` evaluates known increases only: a passing gate
does not guarantee that unknown resources stay below the threshold. Only
explicitly reviewed `aws_iam_*` types are classified as no direct charge; a name
prefix is not evidence, so other IAM types stay unknown.
For selected resources with no direct charge, `estimate` reports
`no-direct-charge`, explains that related services can still incur charges,
and includes a clickable AWS documentation reference. Unknown resources
remain unknown.
Where a supported EC2 Graviton alternative has a cheaper regional hourly
catalog quote, a conditional comparison is shown. Linux, runtime, architecture
and workload compatibility must be verified; this is not guaranteed savings.
For a statically estimated gp2 volume, a cheaper gp3 baseline storage quote is
also shown as a conditional alternative. Verify performance requirements and
additional performance charges before migrating.

`estimate --specs-file rules.yaml --pricing-source aws-regional` (or
`distributed`) can evaluate user-defined catalog components for a resolved
resource type. For example, the following is a **fictional** rule illustrating
the format, not a validated AWS pricing model:

```yaml
version: 1
resources:
  aws_example_service:
    components:
      - name: compute
        service_code: ExampleService
        product_family: Compute
        filters:
          instanceType: {attribute: instance_type}
        usage_type_suffix: InstanceHours
        unit: Hrs
        quantity: {fixed: 730}
```

Each component requires an exact product family, at least one exact string
filter (or `{attribute: terraform_attribute}`), usage-type suffix, unit, and
integer monthly quantity (`{fixed: 730}` or `{attribute: size}`). Quantities
are multiplied by the resolved resource count. Region is taken from the
resource/provider or the `--region` assumption. The catalog must contain
exactly one matching product and one supported On-Demand term; missing,
ambiguous or unresolved inputs stay unknown. A matching explicit `--usage-file`
scenario takes precedence. User rules override built-in static estimates for
their resource type and are labeled `manual-scenario`: applicability,
component overlap, account-wide tiers and all other charges are not verified.
Tier calculations start at zero shared usage. These rules do not execute Python,
automatically discover pricing models, or provide coverage for all AWS services
and locations.

The same file can be used with `scan-plan --specs-file rules.yaml
--pricing-source aws-regional` (or `distributed`). For matching resource
changes, user-defined scenarios replace the built-in plan model and compare
the before/after components. Required unknown or sensitive values and
unresolved provider regions remain unknown. User-defined scenarios do not
contribute to `--fail-on-cost-increase`.

The bundled experimental rules are available with `estimate --specs
--pricing-source aws-regional` (or `distributed`). They are packaged with the
wheel and remain explicit partial scenarios, not comprehensive service models.
Usage-based components with a baseline do not assume consumption: supply
explicit resource quantities through `--usage-file`. Built-in rules can fail
to match a catalog product and do not verify all resource configuration.
Use the existing built-in estimators without `--specs` for their documented
guards.
The experimental EC2, EBS, EKS, NAT and RDS rules reject unsupported or
unresolved configuration before querying. The experimental ECS task
definition, ElastiCache, Redshift and OpenSearch rules are disabled until
their node/task quantities can be calculated correctly. Existing estimators
remain available without `--specs`.

For static estimates, repeat `--compare-region us-west-2` to compare supported
priced components or explicit usage scenarios in additional regions. Each
comparison preserves the same quantities and reports missing or ambiguous
prices as unknown. Results are partial price comparisons, not relocation
recommendations: migration, data transfer, latency, compliance and other
charges are not evaluated.

Opt in to illustrative usage scenarios with `estimate --usage-profile
small|medium|large --pricing-source aws-regional` (or `distributed`). These
are neither measured usage nor industry averages. For example, the small
profile assumes 100 GB-month of S3 storage, 5 GB of log ingestion and 10
GB-month of log storage, and one million Lambda requests averaging 200 ms;
Lambda duration is calculated only when memory is resolved. Medium and large
multiply variable usage by 10 and 100 respectively, not fixed hours or
resource counts.

Profiles cover the existing usage models only. Unsupported configurations,
unresolved counts or regions, and missing catalog prices are reported with
their reasons. Per-resource quantities and prices appear separately in
`usage_profile`; they are not added to the known subtotal and may overlap
with fixed costs. An explicit `--usage-file` entry takes precedence for its
resource. Catalog tiers can include free allowances, while account-wide usage,
discounts and other charges are excluded. These scenarios are not complete
costs; `--offline` requires the relevant catalog in cache.

For explicit, standalone usage scenarios, create a JSON file such as
`usage.json`, using the exact addresses in the estimate, including module and
Terragrunt unit prefixes where present:

```json
{
  "aws_s3_bucket.data": {"standard_storage_gb_month": 60000},
  "aws_lambda_function.worker": {"monthly_requests": 1000000, "monthly_duration_gb_seconds": 400000},
  "aws_cloudwatch_log_group.logs": {"standard_custom_ingested_gb": 100, "stored_gb_month": 200},
  "aws_ecr_repository.images": {"active_storage_gb_month": 100},
  "aws_apigatewayv2_api.http": {"monthly_http_request_units": 1000000},
  "aws_sqs_queue.jobs": {"monthly_standard_request_units": 1000000},
  "aws_dynamodb_table.data": {"monthly_read_request_units": 1000000, "monthly_write_request_units": 500000, "stored_gb_month": 50},
  "aws_sns_topic.fifo": {"monthly_fifo_publish_requests": 1000000},
  "aws_sns_topic.standard": {"monthly_standard_request_units": 1000000},
  "aws_athena_workgroup.sql": {"monthly_on_demand_sql_billable_tb": 1.5},
  "aws_athena_workgroup.spark": {"monthly_spark_billable_dpu_hours": 100},
  "aws_kinesis_stream.provisioned": {"monthly_standard_shard_hours": 1460, "monthly_put_payload_units": 1000000},
  "aws_secretsmanager_secret.example": {"secret_months": 1.5, "monthly_api_calls": 10000},
  "aws_kms_key.example": {"key_version_months": 1.5, "monthly_billable_standard_requests": 10000}
}
```

```bash
uv run optimizemycosts estimate ./terraform --region eu-central-1 \
  --pricing-source aws-regional --usage-file usage.json --json
```

`--pricing-source distributed --catalog-url <catalog-url>` is also supported;
`--offline` requires the relevant catalog data to be cached. The bundled
`public` catalog does not contain these usage tiers. Each address must identify
one root-module resource with a resolvable region, without `for_each` or
multiple instances. Only the supplied fields are priced; omitted fields remain
unknown, not zero:

- S3: average Standard storage in GB-month; other storage classes and requests
  are excluded.
- Lambda: On-Demand invocation requests and **billable** GB-seconds; explicitly
  set `architectures = ["x86_64"]` or `["arm64"]` in the resource. GB-seconds
  must already account for billed duration and configured memory. Lambda@Edge,
  provisioned concurrency and other charges are excluded.
- CloudWatch Logs: Standard-class custom log ingestion in GB and average stored
  GB-month. Set `log_group_class = "STANDARD"`; vended logs, Infrequent Access,
  queries and other charges are excluded.
- ECR: private repository active storage in GB-month; archived storage, public
  repositories, scanning and transfer are excluded.
- API Gateway: HTTP API billable request units. Set `protocol_type = "HTTP"`;
  REST/WebSocket APIs, transfer and other charges are excluded. Enter billable
  units, accounting for request payload size, rather than assuming every call
  consumes one unit.
- SQS: billable Standard and FIFO request units. Explicitly set `fifo_queue` to
  `true` or `false`. FIFO queue actions can also incur Standard request charges;
  enter these separately. Fair-queue, transfer and other charges are excluded.
- DynamoDB: On-Demand Standard table read and write request units and average
  Standard storage in GB-month. Set `billing_mode = "PAY_PER_REQUEST"` and
  `table_class = "STANDARD"`. Include index storage in the supplied storage
  quantity; index throughput, replicated writes, backups and other charges are
  excluded. Enter billable units rather than raw request counts.
- SNS: FIFO publish requests with `fifo_topic = true`, or Standard API request
  units with `fifo_topic = false`. Enter billable units accounting for payload
  size; delivery, filtering, archive and other charges are excluded.
- Athena: SQL On-Demand billable scanned TB for a workgroup with
  `configuration { engine_version { selected_engine_version = "Athena engine version 3" } }`.
  The input must include per-query minimums and rounding. Capacity reservations,
  Spark, S3, Glue, Lambda and other charges are excluded; whether a workgroup
  uses reserved capacity cannot be resolved.
- Athena Spark: billable DPU-hours for a workgroup with
  `selected_engine_version = "PySpark engine version 3"`; other charges are
  excluded. Spark products are not present in every Athena catalog region.
- Kinesis Data Streams: standard shard-hours and billable put payload units for
  a resource with explicit `PROVISIONED` mode and positive `shard_count`.
  Enter actual monthly shard-hours and payload units, including AWS rounding;
  retention, enhanced fan-out, metrics, and other charges are excluded.
  On-demand modes are not modeled.
- Secrets Manager: `secret_months` is prorated secret storage in months;
  `monthly_api_calls` is an integer count. Supply replica usage separately;
  rotation Lambda, KMS and other charges are excluded.
- KMS: `key_version_months` is the billable key and rotation-version months,
  including applicable prorating; `monthly_billable_standard_requests` is an
  integer **after** allocating the 20,000 eligible free requests shared across
  regions. The engine does not allocate that allowance or infer chargeable key
  versions. Asymmetric and other separately priced requests, custom key stores,
  multi-region replicas and other charges are excluded.

Each resource starts independently at the first tier. Catalog tiers may
include free allowances, but shared account usage and other free allowances,
discounts, taxes and other charges are not included. Results are
`scenario` components, not bills or complete resource costs. Usage files are
supported only by `estimate`, not `scan-plan`.

For other resource types, a usage file can instead provide explicit raw
catalog components. For one component:

```json
{
  "aws_codebuild_project.example": {
    "catalog_scenario": {
      "offer_code": "CodeBuild",
      "sku": "REPLACEWITHSKU",
      "unit": "minutes",
      "quantity": 100,
      "tier_start": 0,
      "period": "month"
    }
  }
}
```

Replace the SKU and unit with a product from `catalog prices` in the selected
region. The quantity is the explicitly supplied monthly quantity; `tier_start`
is the already consumed quantity in the relevant shared tiers. Both must be
known, including when either is zero. This returns `manual-scenario`, not a
validated Terraform mapping: the user must verify product applicability,
billing period, aggregation, free allowances and all omitted charges.

For multiple components on one resource, replace `catalog_scenario` with
`catalog_scenarios`, a non-empty array of objects with the same six fields:

```json
{
  "aws_codebuild_project.example": {
    "catalog_scenarios": [
      {"offer_code": "CodeBuild", "sku": "REPLACEWITHSKU1", "unit": "minutes",
       "quantity": 100, "tier_start": 0, "period": "month"},
      {"offer_code": "CodeBuild", "sku": "REPLACEWITHSKU2", "unit": "minutes",
       "quantity": 200, "tier_start": 0, "period": "month"}
    ]
  }
}
```

Each component must be independently verified and given its own tier start;
overlap and completeness are not checked. The total is rounded only after
summing the unrounded component prices. Other resource attributes and modules
remain unresolved.

Instead of entering a different SKU for every region, a usage file may supply
an explicit `catalog_selector`. This works for any AWS Terraform resource type
in the root module and uses its resolved region:

```json
{
  "aws_s3_bucket.example": {
    "catalog_selector": {
      "offer_code": "AmazonS3",
      "product_family": "Storage",
      "attributes": {"storageClass": "General Purpose", "volumeType": "Standard", "operation": ""},
      "usage_type_suffix": "TimedStorage-ByteHrs",
      "unit": "GB-Mo",
      "quantity": 100,
      "tier_start": 0,
      "period": "month"
    }
  }
}
```

Use `catalog_selectors` with a non-empty array of these objects for multiple
components. Each selector must match exactly one regional product, with the
specified usage type, unit and supported On-Demand tiers. Missing or ambiguous
matches fail rather than guess. Selectors are still **manual scenarios**:
their applicability to the Terraform resource, the quantities, tier start and
excluded costs must be verified by the user; no automatic recommendation or
complete cost is implied.

To run selectors across multiple services and all their catalog locations,
save a batch file:

```json
{
  "schema_version": 1,
  "scenarios": [
    {
      "id": "s3-standard-storage",
      "offer_code": "AmazonS3",
      "regions": "all",
      "product_family": "Storage",
      "attributes": {"storageClass": "General Purpose", "volumeType": "Standard", "operation": ""},
      "usage_type_suffix": "TimedStorage-ByteHrs",
      "unit": "GB-Mo",
      "quantity": 100,
      "tier_start": 0,
      "period": "month"
    }
  ]
}
```

```bash
uv run optimizemycosts catalog batch-estimate scenarios.json
uv run optimizemycosts catalog batch-estimate scenarios.json --catalog-url "$OPTIMIZEMYCOSTS_CATALOG_URL" --fetch
```

Add more scenario objects for other offers; use an explicit location array in
place of `"all"` if needed. The batch is offline by default; `--fetch` permits
network downloads, potentially including many catalog shards. `"all"` means
locations listed by the chosen catalog, not proof of complete AWS coverage.
The same supplied quantity and tier start are evaluated independently in each
location, not summed as actual usage. Results include SKU, exact tiers and
errors per location. Unresolved entries or stale-catalog warnings return a
nonzero exit code while still emitting JSON.

Scan a project for supported Terraform, Docker, and application-code findings:

```bash
uv run optimizemycosts scan . \
  --scanners terraform,docker \
  --pricing-source public
```

All scanning is static and local: no AWS credentials, no AWS API calls and no
LLM calls are made.

## Recommendations

`estimate` attaches recommendations to resources. Each one has an `id`, a `kind`, limitations
and an AWS documentation link, and none of them changes the estimate:

| Kind | Meaning | Rules |
|---|---|---|
| `price` | The alternative is re-priced with the same model, values and catalog; shown only when cheaper | EC2, RDS, ElastiCache and OpenSearch Graviton; EC2 current generation (t2, m4, c4, r4); gp2 → gp3; Fargate ARM64 |
| `conditional` | Priced the same way, but only applies if the stated condition holds; the evidence is reported | Single-AZ RDS and one NAT gateway in non-production units (from `dev`, `staging`, `qa`… in the unit path, address or `Environment` tag; any `prod` hint disables it); gateway instead of interface endpoints for S3 and DynamoDB |
| `configuration` | A cost pattern in the code whose saving depends on usage; no amount is given | Log groups without retention; x86_64 Lambda functions; io1 volumes |

`recommendation_summary` counts the largest saving per resource only, because alternatives for
one resource overlap, and keeps conditional savings separate from price-based ones. Resources
that are not created or whose count is unresolved get no recommendations.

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
| `aws_redshift_cluster` | Single-AZ provisioned compute node-hours; managed storage, snapshots, and concurrency scaling are unknown |
| `aws_opensearch_domain` | On-Demand data-node hours only; other node types, storage, and extended support remain unknown |
| `aws_elasticache_replication_group` | Redis, Memcached, and Valkey node-hours |
| `aws_ecs_service` | Linux Fargate CPU and memory × planned desired count |
| `aws_ecs_task_definition` | No direct charge; task CPU and memory inform linked service estimates |
| `aws_ebs_volume` and inline EC2 volumes | gp2/gp3 storage |
| `aws_nat_gateway` | Fixed hourly component; data processing is not estimated |
| `aws_lb` | Regional ALB/NLB fixed hourly component; capacity units and related usage are unknown |
| `aws_eip` | AWS-owned public IPv4 hourly charge; BYOIP and custom pools are not guessed |
| `aws_vpc_endpoint` | Interface endpoint hours × subnets (AZs); gateway endpoints are free; data processing is not estimated |
| `aws_kms_key` | Customer managed key-month; rotation versions and requests are not estimated |
| `aws_secretsmanager_secret` | Secret-month; replicas and managed external secrets stay unknown |
| `aws_cloudwatch_metric_alarm` | Single-metric standard or high-resolution alarm; metric math and anomaly detection stay unknown |
| `aws_cloudwatch_log_group` | Flagged as usage-based and unknown without log volume |
| VPC, subnet, route, security group, internet gateway, ECS cluster, IAM, and selected supporting resources | Direct resource charge is reported as none; related service and usage charges remain separate |

This is a partial coverage list, not a claim that every AWS resource or cost
dimension is supported. None is claimed fully validated against the complete
resource lifecycle and independent pricing evidence. Unsupported resources are
reported explicitly.

For `scan-plan`, ECS estimates require the service's task-definition ARN to
match exactly one task definition in the same plan's `resource_changes` and
region, an explicit `FARGATE` launch type, and known Linux CPU, memory, architecture and
desired count. Changed and unchanged task definitions are supported; before and
after are matched separately. JSON metadata reports task-match status and
matched address. Terraform's expression references alone do not prove the
selected ARN, so unknown ARNs, ambiguous or absent matches, Fargate Spot,
Windows and unknown regions or values remain unpriced. The estimate assumes
the desired count runs for 730 hours per month and excludes other charges.

## Explore AWS offers on demand

The generic catalog discovers offer codes and locations from the current AWS
public indexes, without an AWS account or API key. It downloads and indexes
only the requested offer/location, not every AWS service. For example:

```bash
uv run optimizemycosts catalog services --search "Quick Sight"
uv run optimizemycosts catalog regions AmazonQuickSight
uv run optimizemycosts catalog prices AmazonQuickSight --region eu-central-1 --limit 5
uv run optimizemycosts catalog inventory ./terraform --region eu-central-1 --fetch
uv run optimizemycosts catalog inventory plan.json --plan --region eu-central-1 --fetch
```

`prices` returns raw AWS products and their price terms, including pricing
tiers; it is **not** a monthly cost estimate. Use `--sku`, `--product-family`,
repeatable `--attribute KEY=VALUE`, `--limit`, and `--offset` to narrow results.
AWS offer codes are not necessarily service names, and not every offer has
pricing in every location. Discovering an offer does not mean Terraform cost
or recommendation models exist for it.

For a manually selected SKU, `catalog estimate` can calculate one raw price
component without a Terraform resource:

```bash
uv run optimizemycosts catalog estimate CodeBuild --region us-east-1 \
  --sku REPLACEWITHSKU --unit minutes --quantity 100 --tier-start 0
```

This returns an unverified scenario, not a resource cost model. Explicit unit,
quantity, tier start and region are required. Only a single matching regional
product with one unconditional On-Demand term and contiguous USD tiers in
one unit is supported; incompatible or ambiguous terms fail instead of
guessing. Free tiers may be embedded in the price list, so users must check
their applicability and shared usage. `--catalog-url` and `--offline` work as
with `catalog prices`.

`inventory` scans root `.tf` resources or, with `--plan`, managed resources in
one Terraform/Terragrunt plan JSON, including module addresses. It reports
name-based candidates as **unverified**. The `related` mappings associate S3
buckets, Lambda functions, CloudWatch log groups, ECR repositories, HTTP APIs,
SQS queues, DynamoDB tables, SNS topics and OpenSearch domains with
their service offers; they do not imply a complete resource-level cost model or that
every offer price applies to the resource. `--map aws_type=OfferCode` overrides
one mapping. `--fetch` explicitly downloads unique candidates and reports
individual failures with a nonzero exit code. HCL module calls, provider regions,
and dynamic resource counts are not resolved; plan provider aliases are not
resolved either. The specified region is an assumption when no resource
region is known. Unknown or changing resource regions are skipped.

To discover resource-to-offer candidates from an existing Terraform provider
schema and audit the existing usage rules across cached regions:

```bash
terraform providers schema -json > provider-schema.json
uv run optimizemycosts catalog schema-candidates provider-schema.json
uv run optimizemycosts catalog resource-coverage provider-schema.json --provider-version 6.73.0
uv run optimizemycosts catalog audit-models --resource aws_s3_bucket --all-regions
uv run optimizemycosts catalog audit-models --all-resources --region eu-central-1
```

`resource-coverage` is offline and requires no AWS index. The version is supplied
by the caller and is not inferred from the schema JSON; pass `--lock-file
.terraform.lock.hcl` to read it from the lock file (the report records
`provider_version_source`). It
lists every AWS resource in that schema, separately reports static and plan
support, and labels models partial, catalog-only, declared no-direct-charge
without independent verification, or unsupported. `aws_nat_gateway`, `aws_eip`,
`aws_ebs_volume`, `aws_lb` (ALB/NLB hourly), `aws_instance`, `aws_db_instance` (MySQL, PostgreSQL and
MariaDB), `aws_elasticache_replication_group`, `aws_redshift_cluster`, `aws_opensearch_domain`,
`aws_kms_key`, `aws_secretsmanager_secret`, `aws_cloudwatch_metric_alarm` and `aws_vpc_endpoint` (interface) can be
`verified`: every validation gate must pass at report
time (cited AWS documentation, no unreviewed provider-schema attribute, catalog
price and SKU matching an independent reference from raw AWS offer files, and the
reviewed provider version). Verified does not mean a complete bill: usage-based
and external components such as NAT data processing and EBS snapshots stay listed
as excluded and are never zero, and unsupported configurations (regional or
private NAT, BYOIP/IPAM addresses, gp3 above the included baseline, other volume
types, Outposts, Spot or dedicated EC2, other RDS engines, warm OpenSearch nodes) stay unknown. For the
instance-style models the reference is a full table of every row (EC2, RDS, ElastiCache, Redshift,
OpenSearch) derived from the raw offer files, compared with the catalog in both directions and with what the
product actually selects for each key. A new provider attribute or a stale price
reference removes the label until reviewed.

The AMI does not reveal the operating system, so EC2 is priced as Linux under an explicit assumption: every
report (terminal, JSON, Markdown, PR comment, SARIF properties) lists it with its source and the number of
resources it affects. `--assume-os linux` states it explicitly; `--assume-os none` leaves EC2 instances unknown.
Documented provider defaults (for example RDS `multi_az` or ElastiCache `engine`) apply only when the
configuration provably omits the argument. Built-in specs are separately marked
opt-in or disabled.
Coverage rows also report a conservative cost classification, evidence links
and known component coverage for the initial priority resources. Resources with
no independent classification evidence remain unknown, including legacy
unverified no-direct-charge classifications. `service_pricing_reviewed` means
only that the linked service pricing was reviewed, not that a model is verified;
the VPC-only no-direct-charge classification excludes related services and traffic.
VPC Flow Logs ingestion and archival remain unknown without usage data; they
are not counted as free.
`schema-candidates` and `audit-models` are offline and require cached AWS indexes.
`schema-candidates` groups resources by unverified offer candidate, with a separate breakdown
of current classifications and model support. Ambiguous candidates stay separate;
unmatched resources are grouped only by name prefix. These groups accelerate
review and do not infer resource charges or prices. The audit
also requires the relevant cached offers. Generating the provider schema
separately requires an installed Terraform AWS provider; the tool does not run
Terraform or initialize a backend. Schema candidates are name-based or existing
offer mappings, not validated models. The audit checks the *same* product
filters, regional attributes, units and On-Demand tiers used by the usage
calculator. It returns `compatible`, `incompatible` or `unavailable` per rule
and region and exits nonzero if any check is incompatible, unavailable or
the catalog has warnings.
Compatibility is not proof of Terraform applicability, usage, complete cost,
or recommendation correctness, and does not promote or create rules. Stale
cached data and missing products are reported; they do not prove AWS availability.
In new audit results, `reason_code` distinguishes absent usage-type matches,
product-filter mismatches, ambiguous products, invalid terms and unavailable
catalogs. These describe the cached snapshot and query, not root-cause proof;
stale-cache warnings must be considered separately.

Save audit snapshots before and after a separately refreshed catalog, then
compare them offline:

```bash
uv run optimizemycosts catalog audit-models --resource aws_s3_bucket --region eu-central-1 > before.json
# Refresh the relevant catalog separately, then repeat the same audit selection.
uv run optimizemycosts catalog audit-models --resource aws_s3_bucket --region eu-central-1 > after.json
uv run optimizemycosts catalog compare-model-audits before.json after.json
```

Audit JSON is written even when the audit exits nonzero. Comparison detects
changed catalog rule filters, SKUs, units, effective dates and exact price
tiers, as well as added/removed or unresolved results. It requires review and
exits nonzero for these changes, unresolved results or catalog warnings.
When both snapshots contain product usage types, changes in those types are
also reported.
Publication-date-only updates are reported separately. Both snapshots must
use the current audit schema; older reports must be regenerated. Fingerprints
do not cover Terraform guards or recommendation logic, and snapshots are
unsigned; a clean comparison is not proof of correct cost or advice.

The compressed SQLite catalog is stored under
`${XDG_CACHE_HOME:-~/.cache}/optimizemycosts/offer-catalog-v2/`, separately
for each offer/location. Indexes and offers are cached for 24 hours;
`--offline` uses existing entries only and warns when stale. Refresh failures
may fall back to stale data with a warning. A first download also needs disk
space for the entire temporary AWS JSON and the SQLite index; downloads above
2 GiB are rejected. Docker requires a persistent cache volume writable by
container UID 1001 to reuse entries. Existing `aws-regional` cost models can
reuse a compatible generic cache, but other raw offers remain unmodeled.
Weekly CI refreshes the bundled supported prices, not the entire lazy catalog;
the latter refreshes when requested.

### Optional: preload an offline offer catalog

This is a producer/direct-AWS workflow, not a required step for the intended
end-user experience. The planned GHCR distribution will fetch prebuilt shards
as needed; that automatic default is not yet available. Today the default
`public` pricing source uses the limited bundled catalog. Distributed catalogs
require an explicit `--pricing-source distributed` and catalog URL; offline
use requires the needed shards to be cached on persistent storage.

Preload selected offers and locations, or explicitly select every offer and
its published locations:

```bash
uv run optimizemycosts catalog preload \
  --service AmazonQuickSight --service AmazonS3 --region eu-central-1
uv run optimizemycosts catalog preload --all-services --all-regions
uv run optimizemycosts catalog prices AmazonQuickSight --region eu-central-1 --offline
```

Preloading downloads public AWS files without credentials. It does not read or
send Terraform code or plans. Subsequent `--offline` catalog queries and
`--pricing-source aws-regional --offline` estimates use locally available
entries; estimates remain limited to the supported models above. A full preload
can require substantial bandwidth, time and disk space; its actual size depends
on AWS data. Each offer has a default 2 GiB download limit, configurable with
`--max-offer-gib`. During indexing both temporary JSON and the SQLite database
need disk space.

Preload refreshes the service and region indexes, validates versioned URLs and
reuses unchanged SQLite files. Run it again to resume an interrupted run or
refresh changed versions. Downloads are sequential, with limited retries.
Use `--workers 2` through `--workers 8` to process locations of the same
service concurrently; the default is one worker. Parallel downloads increase
network, memory and temporary disk usage and may encounter AWS throttling.
Do not run multiple producers against the same cache or output concurrently.
Progress goes to stderr; JSON results and per-location failures go to stdout.
Failures or explicitly selected locations not listed for a service return a
nonzero exit code; previously completed entries remain usable. Stale data is
not reported as a successful refresh. Check the result before assuming a
full catalog was built.

The scope is the regional offer files published by AWS's public offer indexes.
Products and term types within those files are retained, but separate Savings
Plans price lists, account-specific prices and other data outside those offers
are not included. AWS might not publish every service/location combination.
The existing weekly workflow does not download this full catalog; schedule the
preload command on a machine with persistent storage if periodic updates are
needed. SQLite files can be reused across Docker runs through a writable volume
owned by container UID 1001.

### Local SQLite distribution prototype

The producer downloads AWS JSON and converts it to SQLite once. Export already
cached entries and serve only the export directory locally:

```bash
uv run optimizemycosts catalog preload --service AmazonEC2 --region eu-central-1
uv run optimizemycosts catalog export "$HOME/omc-catalog-export"
python -m http.server 8765 --bind 127.0.0.1 --directory "$HOME/omc-catalog-export"
```

From another terminal the client downloads only the SQLite shard needed for a
supported estimate:

```bash
uv run optimizemycosts estimate ./terraform --pricing-source distributed \
  --catalog-url http://127.0.0.1:8765 --json
uv run optimizemycosts scan-plan plan.json --pricing-source distributed \
  --catalog-url http://127.0.0.1:8765 --json
uv run optimizemycosts catalog prices AmazonEC2 --region eu-central-1 \
  --catalog-url http://127.0.0.1:8765 --limit 1
```

`OPTIMIZEMYCOSTS_CATALOG_URL` can be used instead of `--catalog-url`. The
client sends neither Terraform code nor plan JSON and does not download raw
AWS JSON; the catalog server can see the requested shard hash and client IP.
Downloaded shards can be used with `--offline` and the same URL. Missing or
corrupt shards result in unknown prices, never a silent AWS fallback. Resource
mappings and calculations remain limited to existing supported models.

Export includes only source cache entries that already exist; it does not
assert full AWS coverage. To refresh, run `preload` and then `export` again to
the same directory. Previous content-addressed shards remain for existing
clients; automatic cleanup is not implemented. Manifests are cached for 24
hours; shards are checked using SHA-256 and SQLite metadata, with a 2 GiB
per-shard limit. Hashes verify agreement with the manifest, not authenticity:
the manifest is not signed. Only HTTPS or localhost HTTP URLs are accepted.
This is a local prototype; public hosting and scheduled weekly publication
are not configured.

To prepare the export as a local OCI image layout:

```bash
uv run optimizemycosts catalog export-oci "$HOME/omc-catalog-export" "$HOME/omc-catalog-oci"
```

Alternatively, a catalog producer can refresh selected offers and build a
snapshot in one command:

```bash
uv run optimizemycosts catalog prepare-oci "$HOME/omc-catalog-oci" \
  --service AmazonQuickSight --region eu-central-1
# Explicit opt-in to every service and its published locations:
uv run optimizemycosts catalog prepare-oci "$HOME/omc-catalog-oci" \
  --all-services --all-regions
```

The producer checks AWS versions and reuses unchanged cached SQLite files.
Only successfully checked, currently listed entries are included; services
with empty AWS region indexes are reported as `empty`. Any failed or explicitly
unlisted selection prevents the OCI index from being replaced. The cache may
contain updates from before the failure, so rerunning resumes from those.
The temporary export is moved into the OCI layout shard by shard, rather than
keeping two new full copies. Allow approximately one additional catalog copy
beyond the producer cache, plus retained old OCI blobs, download/indexing
temporary files and overhead. When the export and output are on different
filesystems, copying may temporarily require space for one additional shard.
The command does not publish to a registry.

The layout contains a catalog index, one OCI artifact manifest per service and
one SQLite blob per location. Only exported shards are included. A repeat
reuses verified blobs, retains old blobs and atomically replaces the layout
index after successful validation. The command does not publish to a registry.

The distributed client can also read a **public** GHCR catalog using an OCI
URL. This is an example URL, not a catalog that is currently published:

```bash
uv run optimizemycosts scan-plan plan.json --pricing-source distributed \
  --catalog-url oci+https://ghcr.io/example-owner/omc-catalog:latest --json
```

Public GHCR uses an automatically obtained anonymous pull token; no GitHub
or AWS key is required. For private GHCR packages, both
`OPTIMIZEMYCOSTS_GHCR_USERNAME` and `OPTIMIZEMYCOSTS_GHCR_TOKEN` can be set
in a trusted environment. The token must have package read access; keep it
out of source files, command arguments and logs. These credentials are used
only for the GHCR token endpoint, not for blob redirects.
For local testing, `oci+http://127.0.0.1:PORT/repository:tag` is also accepted.
The client fetches the index, the selected service manifest and only the
requested SQLite shard. Indexes are cached for 24 hours; service manifests and
shards are checked against their SHA-256 digests. Cached entries can be used
offline. The registry sees the requested repository, shard hash and client IP,
not the Terraform source or plan. The catalog index is not signed: hashes
provide integrity relative to that index, not publisher authentication.

An opt-in [OCI catalog publishing workflow](.github/workflows/publish-oci-catalog.yml)
prepares all published locations, uploads a candidate to a separate GHCR
package, verifies its root digest and only then updates `latest`. Production
publication has not been run on GitHub. Its weekly schedule is Tuesday 01:37 UTC
(04:37 in Türkiye) and is disabled unless the repository variable
`OMC_CATALOG_PUBLISH_ENABLED` is set to `true`; manual
full publication requires explicitly checking the `publish` input. A manual
`prepare_only` dispatch builds the full catalog without authenticating to GHCR,
uploading a package or changing `latest`; it reports shard counts, preparation
time and disk usage after preparation, and attempts to save its producer cache
for a later run. It still
downloads AWS price lists and consumes runner time, disk space and private
Actions usage. A manual
`verify_full` dispatch prepares all offers, uploads a run-tagged candidate to
the separate `-aws-catalog-candidate` package, checks its root digest and
verifies selective OpenSearch pricing and an offline CLI estimate. It does not
download the entire catalog again or promote `latest`. It may create the
candidate package and uploads the complete catalog; check an existing package's
visibility first. A full candidate upload and these checks passed on GitHub;
they do not validate every service's cost model. A manual
`verify` dispatch instead publishes two QuickSight regions to a separate
`-aws-catalog-smoke` package, copies it back and verifies the digest without
updating `latest`. It then checks that the application downloads only the
requested region and can read it offline, using workflow credentials. The
test starts from an empty, isolated smoke cache and deliberately selects an
unlisted location alongside two valid ones. It checks that preparation fails
without publishing a partial snapshot, saves and restores the cache, compares
both SQLite shards and retries with the valid locations. Unchanged versions
must be reused. Both successful-preparation and failure-and-resume cache tests
have passed on GitHub. The latter tests an unlisted
location, not an interrupted download or runner termination. Select only one
of `publish`, `prepare_only`, `verify_full` and `verify`. The single-region ORAS round trip
and the two-region application-client verification succeeded on GHCR. The test
creates a package and candidate tag and does not change their visibility.
New GHCR packages default to private; check an existing smoke package's
visibility before running it. Do not enable full publication
until the private-package access, runner disk and GitHub usage limits are
acceptable. A new GHCR package may be private; visibility is not changed by
the workflow.

The workflow uses four workers and attempts to save completed cache entries
even if preparation fails. Cancellation or runner failure can prevent saving;
GitHub may also evict the cache or it may exceed available quota, requiring a
full AWS download later. A full `prepare_only` run succeeded on GitHub in
about 20 minutes, with 6.3 GB of runner disk free after preparation and cache
saving. A subsequent full candidate run took about 53 minutes in total, including
about 47 minutes for upload and digest verification; upload-time disk usage has
not been verified.
Candidate tags and old OCI blobs are not automatically deleted. Standard
public-repository runners are currently free; private-repository usage has
limits and may incur charges. The example URL is not a ready-to-use endpoint.
The original HTTP(S) distribution remains supported.

#### Persistent catalog with Docker

Build the local image and preload EC2 and RDS for one location:

```bash
docker build -t optimizemycosts:catalog-local .
docker run --rm \
  --mount type=volume,source=optimizemycosts-aws-catalog,target=/home/omc/.cache \
  optimizemycosts:catalog-local \
  catalog preload --service AmazonEC2 --service AmazonRDS --region us-east-1
```

Docker creates a new volume automatically. The image prepares the cache
directory for container UID 1001; check write permissions if using an existing
volume. Mount the same volume in subsequent runs:

```bash
docker run --rm --network none \
  --mount type=volume,source=optimizemycosts-aws-catalog,target=/home/omc/.cache,readonly \
  optimizemycosts:catalog-local \
  catalog prices AmazonEC2 --region us-east-1 --limit 1 --offline
```

`--network none` disables all network access for this query. The volume survives
container removal and image rebuilds; `docker volume rm` deletes its data.
To preload every offer/location, replace the first command's `catalog preload`
arguments with `--all-services --all-regions`. This is a large download; the
complete catalog is not prepackaged in the image.

## Pricing sources and estimate limits

- `--pricing-source public` uses the bundled catalog, refreshes it from the
  public catalog over HTTPS when needed, and caches it locally for 24 hours.
  This is the default and no AWS account credentials are required.
- `--pricing-source aws-regional` is an opt-in source for `estimate`, `scan`,
  and `scan-plan`. It downloads the official public AWS offer file only when a
  supported price is requested, for that service and region. The request URL
  identifies the service and region; no AWS credentials or project code are
  sent. Parsed supported prices are cached for 24 hours in
  `${XDG_CACHE_HOME:-~/.cache}/optimizemycosts/regional-v1/`. A failed refresh
  can use a stale cache with a warning; missing or unsupported prices are unknown.
- `--offline` makes no pricing network requests: `public` uses the bundled
  snapshot, while `aws-regional` uses only previously downloaded regional cache
  entries. An absent regional cache is reported as unknown, not as zero.
- `--pricing-source none` performs a structural scan without prices.

For example:

```bash
uv run optimizemycosts estimate ./terraform --region eu-central-1 \
  --pricing-source aws-regional --json
```

The regional source currently models the same selected price components as the
bundled catalog, not all AWS services or pricing dimensions. AWS does not offer
every service or region in the same format. The first request downloads the
entire regional service offer (EC2 can be hundreds of MB), temporarily stores
it on disk, and streams its parsing; downloads over 2 GiB are rejected. Only the
compact normalized result is retained. A container needs a writable, persisted
cache volume to reuse it between runs. Publication dates are included per quote;
different service offers may have different dates.

Automatic public catalog refresh requires the configured URL to be publicly
accessible; private repositories cannot serve it anonymously. Set
`OPTIMIZEMYCOSTS_AWS_CATALOG_URL` to an accessible catalog URL if needed, or
use `--offline` with the bundled snapshot.

The [catalog workflow](./.github/workflows/update-aws-price-catalog.yml)
refreshes supported regional prices on Monday at 23:17 UTC (Tuesday 02:17 in
Türkiye), validates the catalog and tests,
then dispatches the Docker publication workflow. A successful dispatch starts
a separate build; check that build for publication errors. Offline users need
to pull the updated image to receive the new bundled snapshot.

Recurring hourly components use a **730-hour month** assumption where applicable.
Reports include available price provenance, such as SKU and catalog date.
Estimates are not actual account spend and may exclude discounts, Savings Plans,
Reserved Instances, taxes, data transfer, request volume, storage growth,
autoscaling, backups, and other usage-based charges. A missing estimate means
unknown, not free.

## Privacy and security

Local scans do not upload source code or plan JSON to OptimizeMyCosts. Public
pricing mode may download the project's catalog built from AWS public prices;
regional mode downloads public service/region offers directly from AWS; API
mode sends pricing queries to AWS using your configured credentials. The optional GitHub workflow runs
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

Measure offline static scanning with `uv run python -m scripts.benchmark_terragrunt
--units 500`. The benchmark creates a temporary synthetic tree and reports
elapsed time and resource counts; it is not a performance guarantee.

## Project status

OptimizeMyCosts is in active early development. Treat findings as decision
support: verify assumptions and AWS pricing before making infrastructure
changes. See the [changelog](./CHANGELOG.md) for recent updates.

## License

[MIT](./LICENSE)

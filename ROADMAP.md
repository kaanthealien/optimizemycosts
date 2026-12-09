# Roadmap

## Shipped (`v1.0.0`)

- **Distribution:** PyPI (`uvx` / `pipx` / `pip`), Homebrew Tap (`kaanthealien/tap/optimizemycosts`), rootless read-only Docker image (`ghcr.io`), and weekly-published public GHCR OCI AWS catalog ✅
- **Zero-network by default:** Bundled 6-region AWS price catalog + local OCI shard cache, interactive TTY fetch consent (`[y/N/a]`), `--fetch`, and strict `--offline` mode ✅
- **26 verified fixed/provisioned AWS models** (+ ECS Fargate plan-only and EKS static scenario): EC2, ASG, EBS, RDS (MySQL/PostgreSQL/MariaDB), Aurora, ElastiCache, Redshift, OpenSearch, DynamoDB, Amazon MQ, NAT Gateway, ALB/NLB, EIP, VPC Endpoints, VPN, Transit Gateway, Route 53, WAF, KMS, Secrets Manager, CloudWatch Alarms & Dashboards ✅
- **15 usage-based models** with `--usage-file` and illustrative `--usage-profile` scenarios (S3, Lambda, CloudWatch Logs, Flow Logs, ECR, API Gateway HTTP, SQS, SNS, DynamoDB On-Demand, Athena, Kinesis, and usage dimensions of NAT/LB/KMS/Secrets Manager) ✅
- **Recommendation engine:** Re-priced `price` (Graviton/ARM64, current-gen EC2, `gp2 -> gp3`, Fargate ARM64), `conditional` (non-prod Single-AZ / single NAT, Gateway vs. Interface endpoints), and `configuration` rules ✅
- **Static HCL & Terragrunt resolution:** Static expression evaluator, module outputs, `.terraform` / `.terragrunt-cache` remote modules, `--module-source-map`, `deep`/`no_merge` Terragrunt includes, `skip = true`, and `before_hook` copies ✅
- **Reporting & verification:** Terminal, JSON, Markdown, CSV, and SARIF outputs with `cost_completeness`, `--fail-on-cost-increase`, secret redaction, offline provider-schema coverage, and independent raw-offer price evidence verification ✅

## Up Next

### Distribution & Ecosystem
- **GitHub Action (Marketplace):** Ready-to-use `action.yml` wrapping the `ghcr.io` image with a single sticky PR cost-delta comment
- **VS Code / Cursor Extension:** Inline CodeLens cost & savings hints above Terraform `resource` blocks (thin TypeScript wrapper around `optimizemycosts estimate --json`)
- **Homebrew Core (`brew install optimizemycosts`):** Promote from `kaanthealien/tap` once adoption meets `homebrew-core` criteria
- **Automated Homebrew Tap updates:** Auto-bump `Formula/optimizemycosts.rb` on every `v*.*.*` release

### AWS Pricing & Model Coverage
- Expand verified coverage across the remaining AWS provider resource families (starting with EKS extended support & plan review, Bedrock, additional storage types `io1`/`io2`/`st1`/`sc1`, `gp3` extra IOPS/throughput, and Regional NAT per-AZ hours)
- Plan-based usage scenarios and ALB/NLB LCU usage components
- Lazy lookups for explicitly modeled recommendation alternatives
- Additional bundled catalog regions (beyond the 6 default regions)

### Reliability & Static Analysis
- Signed public catalog manifests (Cosign / attestation) and automated schema compatibility checks
- Broader Terragrunt `dependency` output resolution and verified remote module provenance
- More real-world multi-unit Terragrunt plan fixtures and large-plan performance benchmarks
- Expanded plan-secret and secret-redaction regression coverage

## Community

- Good-first-issue labels for new resource models and usage dimensions
- Real-world sanitized plan fixture submissions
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

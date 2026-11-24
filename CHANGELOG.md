# Changelog

## Unreleased

- Added ECS/Fargate task CPU and memory pricing for Linux x86 and ARM.
- Added ECS service desired-count scaling.
- Added public catalog region configuration for six launch regions.
- Added public IPv4 hourly pricing, no-direct-charge resource handling, and explicit unknown-cost findings for CloudWatch Logs usage.
- Added terminal, JSON, Markdown, CSV, and SARIF plan reports.
- Added `--fail-on-cost-increase` for CI cost gates.
- Added a synthetic Terragrunt-style demo plan.
- Added an offline regression test using a Terraform-generated mock Terragrunt plan.
- Added PR cost review, CONTRIBUTING, ROADMAP, and SECURITY documentation.
- Corrected Fargate plan estimates to price running ECS services, not task definitions.
- Generalized data-handling findings and labels to privacy/compliance terminology.
- Bundled regional compute, database, cache, storage, NAT, Fargate, and public IPv4 prices for all six configured regions.

# Contributing

Thank you for considering a contribution to OptimizeMyCosts.

## Development

```bash
uv sync --extra dev --extra catalog-build
uv run pytest
uv run optimizemycosts scan-plan examples/terraform-plan.json --pricing-source public
```

## Adding an AWS resource adapter

1. Keep the plan as the source of truth. Do not infer usage quantities that are
   absent from Terraform/Terragrunt plan JSON.
2. Use the public AWS Price List bulk files or AWS Pricing API for the rate.
3. Record `region`, catalog publication date, SKU, unit price, effective date,
   assumptions, and unknown cost components.
4. Never convert an unsupported or ambiguous price into zero.
5. Add a plan fixture and tests for create, update, and delete behavior.
6. Update the README coverage table.

## Verified models
A model may be labeled `verified` only through `pricing/model_validation.py`.
Add the registry entry with cited documentation, classify every provider schema
attribute (priced, guard, neutral), list excluded components and add lifecycle,
unknown and static tests. The price reference must come from raw AWS offer files
via `python -m scripts.verify_price_evidence --out src/optimizemycosts/data/price-evidence.json`,
not from the catalog builder. After a catalog refresh that changes a price, re-run
the script, review the diff and re-run `catalog resource-coverage`.
## Plan regression fixtures

`tests/fixtures/terraform/terragrunt-mock-plan.json` is a synthetic
`terraform show -json` plan generated from the mock Terragrunt modules. Its
integration test uses deterministic prices and does not require Terraform,
Terragrunt, AWS credentials, or network access. Keep credentials and real
account data out of fixtures.

## Pull requests

- Keep changes focused.
- Run the smallest relevant tests, then the full suite.
- Do not include AWS credentials, plan values, secrets, or personal data in
  fixtures.
- Add documentation for user-visible behavior.

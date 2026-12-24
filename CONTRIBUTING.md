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
2. Use the public AWS Price List bulk files (or the public OCI catalog) for the rate.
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
not from the catalog builder. Instance-style models compare complete reference tables, so add a table
selector to `TABLES` in the script rather than a single component. Argument guards live in one table
(`pricing/price_guards.py`) and documented defaults in `pricing/provider_defaults.py`; both are read by the
plan and the static path. Check any new behavior against a real `terraform plan` (fake credentials and a closed
local endpoint are enough; nothing is applied). The catalog refresh workflow runs the independent script
against the same raw AWS offer files when the catalog changes. Review both diffs and re-run
`catalog resource-coverage` before merging.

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
- Classify no-direct-charge resources in `pricing/no_direct_charge.py` with the AWS pricing page
  that lists the service's billed dimensions; usage-only types go to `pricing/usage_based.py`.
  Without evidence a type stays unknown.
- Measure coverage changes with `python -m scripts.corpus_coverage <corpus>` on a local corpus
  (for example shallow clones of the terraform-aws-modules repositories after `terraform get`).

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/): `<type>(<optional scope>): <summary>`
in the imperative mood, at most 72 characters.

| Type | Use for |
|---|---|
| `feat` | New user-visible capability (a priced model, a resolver feature) |
| `fix` | A wrong result or a crash |
| `docs` | Documentation only |
| `test` | Tests only |
| `refactor` | Code change without behaviour change |
| `chore` | Build, dependencies, catalog refreshes, tooling |
| `ci` | GitHub Actions workflows |

Examples: `feat(static): read remote modules from the terraform init cache`,
`fix(static): treat region = null as the provider region`.

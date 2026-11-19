# optimizemycosts

Local, **zero-trust** CLI that scans your infrastructure-as-code and AI application
code for cloud cost waste and KVKK data-transfer risk — then prints a savings
estimate. Source code and `.env` never leave your machine.

## Why

Cost calculators get used once or twice a year, so SaaS subscriptions churn.
Infracost is the global incumbent. Instead of a SaaS, this is a **productized
service**: the CLI is 100% free and open source and acts as a lead magnet.
It finds money-burning mistakes locally, prints a savings bill, and the
high-ticket work (applying Terraform modules + quantized local-LLM Docker
setups) is sold as engineering consulting.

## Install

```bash
uvx optimizemycosts scan .
# or after clone:
uv run optimizemycosts scan .
```

## Usage

```bash
# Local scan with a rich report
optimizemycosts scan .

# Use a real AWS profile for live pricing
optimizemycosts scan . --region eu-central-1 --profile prod

# CI-friendly JSON
optimizemycosts scan . --json

# Interactive LLM token savings simulation
optimizemycosts llm --model gpt-4o
```

## What it scans

| Layer | Files | What it flags |
| --- | --- | --- |
| Infrastructure | `*.tf` | Over-provisioned GPU/CPU instances, unnecessary NAT gateways, wrong EBS disk types |
| Containers | `Dockerfile`, `docker-compose.yml` | GPU reservations on always-on services, missing resource limits, unpinned images |
| AI code | `*.py`, `*.ts` | Expensive models for simple tasks, KVKK risk from personal data sent to foreign LLMs |

## Layers

1. **Distribution** — `uvx`, standalone binary, Docker image (planned).
2. **Local scanner** — `python-hcl2`, `PyYAML`, Python `ast`. Runs on your machine.
3. **Dynamic pricing** — AWS Pricing API (`boto3`) for live On-Demand costs; LLM token simulation against current per-1M-token prices.
4. **Terminal output** — `typer` + `rich` colored tables: *Current vs. Optimized*, *KVKK Risks*, *Quick-Fix*.

## License

MIT

# OptimizeMyCosts v1.0.0 🚀

> Review Terraform and Terragrunt changes for AWS cost impact before they are applied.

## 🎉 Initial General Release (v1.0.0)

This is the initial release of OptimizeMyCosts, a local-first, zero-trust CLI that estimates supported cloud costs and catches misconfigurations early.

> **Note:** OptimizeMyCosts focuses on On-Demand and fixed-rate infrastructure components. Usage-dependent costs (such as data transfer, request volume) and untracked resources remain explicitly unestimated rather than assumed free.

## ✨ Highlights

### 🐳 Docker Support
Pre-built Docker images are now available for easy CI/CD integration:

```bash
docker pull ghcr.io/kaanthealien/optimizemycosts:latest
docker run --rm -v "$(pwd):/workspace:ro" \
  ghcr.io/kaanthealien/optimizemycosts \
  scan-plan plan.json --pricing-source public
```

### 📊 Comprehensive AWS Pricing
- EC2 instances (Linux On-Demand + Graviton alternatives)
- RDS databases (MySQL, PostgreSQL, MariaDB)
- ElastiCache (Redis, Memcached, Valkey)
- ECS Fargate (CPU + memory, x86 & ARM)
- EBS volumes (gp2/gp3)
- NAT Gateways
- Public IPv4 addresses

### 🛡️ Zero-Trust Security
- Runs locally without sending code to external services
- Read-only workspace mounting in Docker
- No AWS credentials required (public pricing catalog)
- Unprivileged container execution

### 📝 Multiple Output Formats
- Terminal (rich, colorful output)
- JSON (machine-readable)
- Markdown (PR comments)
- CSV (spreadsheets)
- SARIF (security tools)

### 🚦 CI/CD Ready
- `--fail-on-cost-increase` flag for cost gates
- GitHub Actions examples included
- Plan review workflow for automatic PR comments

## 🌍 Supported Regions

Built-in pricing data for:
- 🇩🇪 `eu-central-1` (Frankfurt)
- 🇮🇪 `eu-west-1` (Ireland)
- 🇺🇸 `us-east-1` (N. Virginia)
- 🇺🇸 `us-west-2` (Oregon)
- 🇸🇬 `ap-southeast-1` (Singapore)
- 🇯🇵 `ap-northeast-1` (Tokyo)

## 📦 Installation

### Docker (Recommended for CI/CD)
```bash
docker pull ghcr.io/kaanthealien/optimizemycosts:1.0.0
```

### Python + uv
```bash
git clone https://github.com/kaanthealien/optimizemycosts.git
cd optimizemycosts
uv sync
uv run optimizemycosts scan-plan plan.json --pricing-source public
```

## 📚 Documentation

- [Quick Start](https://github.com/kaanthealien/optimizemycosts#quick-start)
- [CI/CD Integration](https://github.com/kaanthealien/optimizemycosts#docker-in-cicd-pipelines)
- [Contributing Guide](https://github.com/kaanthealien/optimizemycosts/blob/main/CONTRIBUTING.md)
- [Roadmap](https://github.com/kaanthealien/optimizemycosts/blob/main/ROADMAP.md)

## 🐛 Known Limitations

- Only On-Demand pricing (no Reserved Instances, Savings Plans)
- Usage-based costs (data transfer, requests) are flagged but not estimated
- Private catalog mode requires AWS credentials with Pricing API access

## 🙏 Acknowledgments

Built with:
- [uv](https://astral.sh/) - Fast Python package manager
- [Rich](https://rich.readthedocs.io/) - Terminal UI
- [Typer](https://typer.tiangolo.com/) - CLI framework

## 📝 Full Changelog

See [CHANGELOG.md](https://github.com/kaanthealien/optimizemycosts/blob/main/CHANGELOG.md) for detailed changes.

---

**Star ⭐ this repo if you find it useful!**

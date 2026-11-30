# syntax=docker/dockerfile:1
#
# 🔒 Zero-trust distribution image for secure cloud cost scanning
#
# Quick start:
#   docker pull ghcr.io/kaanthealien/optimizemycosts:latest
#   docker run --rm -v "$(pwd):/workspace:ro" ghcr.io/kaanthealien/optimizemycosts scan-plan /workspace/plan.json
#
# Or build locally:
#   docker build -t optimizemycosts .
#   docker run --rm -v "$(pwd):/workspace:ro" optimizemycosts scan /workspace
#
# Security features:
# - Read-only workspace mount (never modifies your source code)
# - Runs as unprivileged user (never root)
# - Source files stay local; optional pricing requests download public catalogs or query AWS
# - Perfect for CI/CD pipelines and untrusted environments

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Install dependencies first (cached layer).
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev

# Install the project itself.
COPY src/ ./src/
COPY specs/ ./specs/
COPY README.md LICENSE ./
RUN uv sync --frozen --no-dev

# Run as an unprivileged user; never as root.
RUN useradd -m -u 1001 omc \
 && mkdir -p /workspace /home/omc/.cache \
 && chown omc:omc /home/omc/.cache \
 && chown -R omc:omc /app
ENV XDG_CACHE_HOME=/home/omc/.cache
USER omc
WORKDIR /workspace

ENTRYPOINT ["optimizemycosts"]
CMD ["scan", "--help"]

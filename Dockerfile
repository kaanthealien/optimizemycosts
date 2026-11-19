# syntax=docker/dockerfile:1
#
# Zero-trust distribution image.
#
#   docker build -t optimizemycosts .
#   docker run --rm -v "$(pwd):/workspace:ro" optimizemycosts scan /workspace
#
# Source is bind-mounted read-only; the container never writes it back or sends
# it anywhere. The only network egress is the (optional) AWS Pricing API call.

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
COPY README.md LICENSE ./
RUN uv sync --frozen --no-dev

# Run as an unprivileged user; never as root.
RUN useradd -m -u 1001 omc \
 && mkdir -p /workspace \
 && chown -R omc:omc /app
USER omc
WORKDIR /workspace

ENTRYPOINT ["optimizemycosts"]
CMD ["scan", "--help"]

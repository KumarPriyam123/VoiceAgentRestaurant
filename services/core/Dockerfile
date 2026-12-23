# syntax=docker/dockerfile:1
# OrderBol core service. Build from the repo root:
#   docker build -f services/core/Dockerfile -t orderbol-core .

FROM ghcr.io/astral-sh/uv:0.12.1 AS uv

FROM python:3.12.16-slim-bookworm AS builder
COPY --from=uv /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1     UV_LINK_MODE=copy     UV_PYTHON_DOWNLOADS=0     UV_PYTHON=/usr/local/bin/python3
WORKDIR /app
# Workspace metadata first so dependency layers cache across source changes.
COPY pyproject.toml uv.lock ./
COPY packages/pycommon/pyproject.toml packages/pycommon/pyproject.toml
COPY packages/ordering/pyproject.toml packages/ordering/pyproject.toml
COPY services/core/pyproject.toml services/core/pyproject.toml
COPY services/mcp/pyproject.toml services/mcp/pyproject.toml
COPY services/agent/pyproject.toml services/agent/pyproject.toml
COPY services/voice/pyproject.toml services/voice/pyproject.toml
COPY evals/pyproject.toml evals/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv     uv sync --frozen --no-dev --no-install-workspace --package orderbol-core
COPY packages/pycommon packages/pycommon
COPY services/core services/core
RUN --mount=type=cache,target=/root/.cache/uv     uv sync --frozen --no-dev --no-editable --package orderbol-core

FROM python:3.12.16-slim-bookworm AS runtime
RUN groupadd --system --gid 10001 app  && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
# Amazon's certificates for databases in Mumbai: with PGSSLMODE=verify-full the server has
# to prove that it is ours. A changed file stops the build.
ADD --checksum=sha256:ca4a9dc14e06c3f84274eff3ffed0e5d4d3463141593e1159eb4a0904df6cd74 --chmod=444 \
  https://truststore.pki.rds.amazonaws.com/ap-south-1/ap-south-1-bundle.pem /etc/ssl/certs/rds-ca.pem
WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv
# Migrations and the menu seed (read-only, root-owned), for
#   alembic -c /app/core/alembic.ini upgrade head
#   python -m orderbol_core.seed --file /app/core/seed/chulha.yaml
COPY services/core/alembic.ini /app/core/alembic.ini
COPY services/core/migrations /app/core/migrations
COPY services/core/seed /app/core/seed
ENV PATH="/app/.venv/bin:$PATH"     PYTHONUNBUFFERED=1     PYTHONDONTWRITEBYTECODE=1
USER app
EXPOSE 8001
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3   CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8001/healthz', timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "orderbol_core.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8001", "--proxy-headers", "--no-server-header"]

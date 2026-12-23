# syntax=docker/dockerfile:1
# OrderBol voice service. Build from the repo root:
#   docker build -f services/voice/Dockerfile -t orderbol-voice .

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
RUN --mount=type=cache,target=/root/.cache/uv     uv sync --frozen --no-dev --no-install-workspace --package orderbol-voice
COPY packages/pycommon packages/pycommon
COPY packages/ordering packages/ordering
COPY services/voice services/voice
RUN --mount=type=cache,target=/root/.cache/uv     uv sync --frozen --no-dev --no-editable --package orderbol-voice

FROM python:3.12.16-slim-bookworm AS runtime
RUN groupadd --system --gid 10001 app  && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
# The voice activity model, at the path that VOICE_MODEL_DIR=/app/models expects. The
# service checks the file again when it starts. The folder is made first: --chmod would
# also apply to folders that ADD makes, and nobody could enter them.
RUN mkdir -p /app/models/silero-vad/v6.3
ADD --checksum=sha256:f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31 --chmod=444 \
  https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/src/silero_vad/data/silero_vad.onnx /app/models/silero-vad/v6.3/silero_vad.onnx
COPY --from=builder --chown=app:app /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"     PYTHONUNBUFFERED=1     PYTHONDONTWRITEBYTECODE=1
USER app
EXPOSE 8004
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3   CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8004/healthz', timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "orderbol_voice.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8004", "--proxy-headers", "--no-server-header"]

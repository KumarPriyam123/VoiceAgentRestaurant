#!/usr/bin/env bash
# Start the local stack: docker compose infra (postgres, redis, n8n) plus all six
# services on the host with reload. Ctrl-C stops the services; infra keeps running.
#   scripts/dev.sh            start and follow logs
#   scripts/dev.sh --trace    the same, with every call traced: http://localhost:16686
#   scripts/dev.sh stop       stop services started by a previous run
#   scripts/dev.sh down       stop services and the compose infra (volumes kept)
source "$(dirname "$0")/lib/common.sh"

RUN_DIR=".run"
LOG_DIR="$RUN_DIR/logs"
PID_DIR="$RUN_DIR/pids"

# name|port|health path|command
SERVICES=(
  "core|8001|/healthz|uv run --no-sync uvicorn orderbol_core.main:create_app --factory --host 127.0.0.1 --port 8001 --reload --reload-dir services/core/src --reload-dir packages/pycommon/src"
  "mcp|8002|/healthz|uv run --no-sync uvicorn orderbol_mcp.main:create_app --factory --host 127.0.0.1 --port 8002 --reload --reload-dir services/mcp/src --reload-dir packages/pycommon/src"
  "agent|8003|/healthz|uv run --no-sync uvicorn orderbol_agent.main:create_app --factory --host 127.0.0.1 --port 8003 --reload --reload-dir services/agent/src --reload-dir packages/pycommon/src --reload-dir packages/ordering/src"
  "voice|8004|/healthz|uv run --no-sync uvicorn orderbol_voice.main:create_app --factory --host 127.0.0.1 --port 8004 --reload --reload-dir services/voice/src --reload-dir packages/pycommon/src --reload-dir packages/ordering/src"
  "gateway|4000|/healthz|pnpm --filter @orderbol/gateway run dev"
  "web|3000|/healthz|pnpm --filter @orderbol/web run dev"
)

stop_services() {
  [[ -d "$PID_DIR" ]] || return 0
  local f
  for f in "$PID_DIR"/*.pid; do
    [[ -e "$f" ]] || continue
    kill_tree "$(cat "$f")"
    rm -f "$f"
  done
  info "services stopped"
}

case "${1:-up}" in
  stop) stop_services; exit 0 ;;
  down) stop_services; ensure_env; dc --profile trace down; exit 0 ;;
  up) ;;
  --trace) TRACE=1; export OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:4318" ;;
  *) die "usage: scripts/dev.sh [up|--trace|stop|down]" ;;
esac

command -v docker >/dev/null || die "docker is not installed"
docker info >/dev/null 2>&1 || die "docker is not running (start Docker Desktop)"
command -v uv >/dev/null || die "uv is not installed"
command -v pnpm >/dev/null || die "pnpm is not installed"

ensure_env
load_env
[[ "${DATABASE_URL:-}" =~ @(localhost|127\.0\.0\.1)[:/] ]] \
  || die "DATABASE_URL does not point at localhost: local dev must never use a deployed backend"

stop_services
mkdir -p "$LOG_DIR" "$PID_DIR" data

info "starting infra (postgres, redis, n8n)"
dc up -d --wait postgres redis n8n
if [[ "${TRACE:-0}" == "1" ]]; then
  info "starting jaeger: http://localhost:16686"
  dc --profile trace up -d jaeger
fi

info "syncing dependencies"
uv sync --all-packages --frozen --quiet
pnpm install --frozen-lockfile --silent

migrate_and_seed "$DATABASE_URL"

set -m  # each background job gets its own process group (Linux kill_tree)
for entry in "${SERVICES[@]}"; do
  IFS='|' read -r name port _ cmd <<<"$entry"
  info "starting $name on :$port"
  # shellcheck disable=SC2086  # cmd is a trusted, word-split command line
  nohup $cmd >"$LOG_DIR/$name.log" 2>&1 &
  echo $! >"$PID_DIR/$name.pid"
done
set +m

trap 'echo; stop_services; exit 0' INT TERM

failed=0
for entry in "${SERVICES[@]}"; do
  IFS='|' read -r name port path _ <<<"$entry"
  if wait_http "http://127.0.0.1:$port$path" 120; then
    printf '  %-8s http://localhost:%s%s  \033[32m200\033[0m\n' "$name" "$port" "$path"
  else
    printf '  %-8s http://localhost:%s%s  \033[31mnot healthy\033[0m (see %s)\n' \
      "$name" "$port" "$path" "$LOG_DIR/$name.log"
    failed=1
  fi
done
if wait_http "http://127.0.0.1:${N8N_HOST_PORT}/healthz" 60; then
  printf '  %-8s http://localhost:%s  \033[32mup\033[0m\n' "n8n" "$N8N_HOST_PORT"
else
  printf '  %-8s \033[31mnot healthy\033[0m\n' "n8n"; failed=1
fi

if [[ "${DEV_DETACH:-0}" == "1" ]]; then
  trap - INT TERM
  info "detached; stop with: scripts/dev.sh stop"
  exit "$failed"
fi
info "following logs (Ctrl-C stops services)"
tail -n 0 -F "$LOG_DIR"/*.log

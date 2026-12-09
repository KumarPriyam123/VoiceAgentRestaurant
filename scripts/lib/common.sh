# Shared helpers for scripts/*.sh. Source it; do not execute it.
# Works in Git Bash on Windows and in bash on Linux (CI, containers).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

COMPOSE_FILE="infra/docker-compose.yml"

info() { printf '\033[36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33mwarn:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

is_windows() { [[ "${OS:-}" == "Windows_NT" ]]; }

# Random hex string, no external tools beyond coreutils.
random_hex() { od -An -N"${1:-24}" -tx1 /dev/urandom | tr -d ' \n'; }

# Create .env from .env.example on first run. Each distinct __PLACEHOLDER__ gets
# one fresh random value, reused everywhere it appears (e.g. inside DSNs).
# On later runs, append any key that .env.example gained since .env was made;
# existing values are never touched.
ensure_env() {
  [[ -f .env.example ]] || die ".env.example is missing"
  local content placeholder
  if [[ ! -f .env ]]; then
    info "creating .env from .env.example with fresh secrets"
    content="$(cat .env.example)"
    for placeholder in $(grep -o '__[A-Z0-9_]*__' .env.example | sort -u); do
      content="${content//${placeholder}/$(random_hex 24)}"
    done
    printf '%s\n' "$content" > .env
    return 0
  fi
  local line key value added=()
  local -A fresh=()
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    key="${line%%=*}"
    grep -q "^${key}=" .env && continue
    value="${line#*=}"
    for placeholder in $(grep -o '__[A-Z0-9_]*__' <<<"$value" | sort -u); do
      [[ -n "${fresh[$placeholder]:-}" ]] || fresh[$placeholder]="$(random_hex 24)"
      value="${value//${placeholder}/${fresh[$placeholder]}}"
    done
    if [[ ${#added[@]} -eq 0 && -s .env && -n "$(tail -c1 .env)" ]]; then
      printf '\n' >> .env
    fi
    printf '%s=%s\n' "$key" "$value" >> .env
    added+=("$key")
  done < .env.example
  if [[ ${#added[@]} -gt 0 ]]; then
    info "added new keys to .env: ${added[*]}"
  fi
  return 0
}

# Export KEY=VALUE pairs from .env. Variables already set in the environment win
# (CI sets TEST_DATABASE_URL for its own Postgres, for example).
load_env() {
  [[ -f .env ]] || return 0
  local line key value
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    key="${line%%=*}"
    value="${line#*=}"
    [[ "$key" =~ ^[A-Z_][A-Z0-9_]*$ ]] || die "bad key in .env: $key"
    if [[ -z "${!key+x}" ]]; then
      export "$key=$value"
    fi
  done < .env
}

# Apply core's migrations, load the menu seed and embed changed dishes, into the
# database at $1. All are idempotent, so dev.sh runs them on every start.
migrate_and_seed() {
  local dsn="$1"
  info "migrating core database"
  DATABASE_URL="$dsn" uv run --frozen --no-sync alembic -c services/core/alembic.ini upgrade head
  info "loading menu seed"
  DATABASE_URL="$dsn" uv run --frozen --no-sync python -m orderbol_core.seed
  info "refreshing menu search embeddings"
  DATABASE_URL="$dsn" PYTHONUTF8=1 uv run --frozen --no-sync python -m orderbol_core.search.cli refresh
}

# Install the evals extras (faster-whisper, sounddevice) on top of the workspace.
# --inexact: never remove what other scripts installed. Python prints Devanagari,
# so force UTF-8 stdio on Windows consoles.
sync_eval_extras() {
  uv sync --all-packages --all-extras --frozen --inexact --quiet
  export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
}

dc() { docker compose -f "$COMPOSE_FILE" --env-file .env "$@"; }

# Path form that `docker run -v` accepts on this host.
host_path() {
  if is_windows; then (cd "$1" && pwd -W); else (cd "$1" && pwd); fi
}

# Kill a background process and all its children (native Windows children too).
kill_tree() {
  local pid="$1"
  if is_windows && [[ -r "/proc/$pid/winpid" ]]; then
    taskkill //F //T //PID "$(cat "/proc/$pid/winpid")" >/dev/null 2>&1 || true
  else
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  fi
}

# Wait until a URL answers 200, or fail after $2 seconds.
wait_http() {
  local url="$1" timeout="${2:-60}" waited=0
  until curl -fs -o /dev/null --max-time 2 "$url"; do
    sleep 1
    waited=$((waited + 1))
    (( waited >= timeout )) && return 1
  done
  return 0
}

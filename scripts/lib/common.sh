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
ensure_env() {
  [[ -f .env ]] && return 0
  [[ -f .env.example ]] || die ".env.example is missing"
  info "creating .env from .env.example with fresh secrets"
  local content placeholder
  content="$(cat .env.example)"
  for placeholder in $(grep -o '__[A-Z0-9_]*__' .env.example | sort -u); do
    content="${content//${placeholder}/$(random_hex 24)}"
  done
  printf '%s\n' "$content" > .env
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
  until curl -fsS -o /dev/null --max-time 2 "$url"; do
    sleep 1
    waited=$((waited + 1))
    (( waited >= timeout )) && return 1
  done
  return 0
}

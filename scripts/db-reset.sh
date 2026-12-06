#!/usr/bin/env bash
# Drop and recreate the local database. Refuses any DSN whose host is not
# localhost / 127.0.0.1 / ::1, so it can never touch a deployed database.
#   scripts/db-reset.sh                 reset DATABASE_URL from .env
#   scripts/db-reset.sh <dsn>           reset another local database
#   scripts/db-reset.sh --check-only <dsn>   only run the safety check
source "$(dirname "$0")/lib/common.sh"

args=()
if [[ "${1:-}" == "--check-only" ]]; then
  args+=(--check-only)
  shift
fi
if [[ $# -ge 1 ]]; then
  dsn="$1"
else
  ensure_env
  load_env
  dsn="${DATABASE_URL:-}"
fi
[[ -n "$dsn" ]] || die "no DSN given and DATABASE_URL is not set"

exec uv run --frozen --no-sync python -m orderbol_core.dev.db_reset "${args[@]}" "$dsn"

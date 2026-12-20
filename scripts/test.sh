#!/usr/bin/env bash
# Unit + integration tests. REQUIRE_PG=1: a Postgres test that would skip fails.
# Locally this starts the compose Postgres; in CI (CI=true) the workflow provides one.
#   scripts/test.sh [extra pytest args]
source "$(dirname "$0")/lib/common.sh"

export REQUIRE_PG=1
ensure_env
load_env
export REQUIRE_PG=1  # .env must not turn the guard off

if [[ -z "${CI:-}" ]]; then
  docker info >/dev/null 2>&1 || die "docker is not running; integration tests need Postgres and Redis"
  info "starting postgres and redis"
  dc up -d --wait postgres redis
fi

info "python tests"
uv run --frozen pytest "$@"

info "typescript tests"
pnpm -r run test

info "nothing secret reaches the browser"
pnpm --filter @orderbol/web run scan:browser

info "all tests passed"

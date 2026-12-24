#!/usr/bin/env bash
# One spoken order through all six real services, with a scripted language model and fake
# speech: no keys, no cost. Checks the order, the call log and that one trace covers it all.
#   scripts/e2e.sh [--keep]       --keep: leave it running to look around
#   scripts/e2e.sh --demo         the same call as a guest of the public demo
#   E2E_SKIP_BUILD=1 scripts/e2e.sh   use the gateway and web builds that are there
source "$(dirname "$0")/lib/common.sh"
ensure_env
load_env
info "starting postgres, redis and jaeger"
dc --profile trace up -d --wait postgres redis jaeger
wait_http "http://127.0.0.1:16686/" 60 || die "jaeger did not start"
if [[ "${E2E_SKIP_BUILD:-0}" != "1" ]]; then
  info "building gateway and web"
  pnpm --filter @orderbol/gateway run build
  NEXT_TELEMETRY_DISABLED=1 pnpm --filter @orderbol/web run build
fi
# As in the web image: the standalone server serves these files from beside itself.
web_build=apps/web/.next/standalone/apps/web
rm -rf "$web_build/.next/static" "$web_build/public"
cp -r apps/web/.next/static "$web_build/.next/static"
cp -r apps/web/public "$web_build/public"
export PYTHONUTF8=1
exec uv run --frozen --no-sync python tests/e2e/run.py "$@"

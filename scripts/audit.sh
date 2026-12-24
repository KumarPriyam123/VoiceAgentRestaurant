#!/usr/bin/env bash
# Known vulnerabilities in the locked Python and Node dependencies (asks osv.dev and npm).
#   scripts/audit.sh
source "$(dirname "$0")/lib/common.sh"

# Accepted only while no fixed version exists; the audit fails again once there is one.
# orjson comes with LangGraph's client for its hosted platform, its Postgres store and
# LangSmith. None of them is used here: the agent's tests pass with orjson's functions
# replaced by ones that fail (docs/security.md).
NO_FIX_YET=(
  PYSEC-2026-4403 PYSEC-2026-4404 PYSEC-2026-4405 PYSEC-2026-4406
  GHSA-8w9h-qcf8-jg86 GHSA-gxwc-9pfr-x84p GHSA-x24x-6cph-g679 GHSA-xx49-6mph-j9xm
)
ignored=()
for id in "${NO_FIX_YET[@]}"; do ignored+=(--ignore-until-fixed "$id"); done

failed=0
uv audit --frozen --preview-features audit-command "${ignored[@]}" || failed=1
pnpm audit || failed=1
exit "$failed"

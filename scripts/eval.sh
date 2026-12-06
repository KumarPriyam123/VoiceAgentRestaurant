#!/usr/bin/env bash
# Run an eval suite; writes evals/results/<suite>/<timestamp>.json (from P02 on).
#   scripts/eval.sh <asr|menu_search|agent|voice|all>
source "$(dirname "$0")/lib/common.sh"
[[ $# -ge 1 ]] || die "usage: scripts/eval.sh <suite>"
exec uv run --frozen orderbol-eval run "$@"

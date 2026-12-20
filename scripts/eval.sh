#!/usr/bin/env bash
# Run an eval suite; writes evals/results/<suite>/<timestamp>.json and .md.
#   scripts/eval.sh asr [--engine ID]... [--source real|synthetic] [--limit N] [--yes]
#   scripts/eval.sh voice --setup "one speaker, laptop microphone, quiet room"
#   scripts/eval.sh <asr|menu_search|agent|voice|all>   (all: a later phase)
# Paid engines show a cost estimate and ask before running (--yes skips the ask).
source "$(dirname "$0")/lib/common.sh"
[[ $# -ge 1 ]] || die "usage: scripts/eval.sh <suite> [options]"
ensure_env
load_env
sync_eval_extras
exec uv run --frozen --no-sync orderbol-eval run "$@"

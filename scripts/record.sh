#!/usr/bin/env bash
# Record a consenting speaker for the ASR test set (P02).
#   scripts/record.sh --speaker S01 [--count 30] [--device N]
#   scripts/record.sh --list-devices
# The first session of a speaker shows evals/asr/CONSENT.md and records consent.
# Audio and consent records stay in ASR_DATA_DIR (gitignored); the manifest and
# TEST_SPEAKERS.txt change and are committed. To withdraw a speaker:
#   scripts/asr.sh delete --speaker S01
source "$(dirname "$0")/lib/common.sh"
ensure_env
load_env
sync_eval_extras
exec uv run --frozen --no-sync orderbol-eval asr record "$@"

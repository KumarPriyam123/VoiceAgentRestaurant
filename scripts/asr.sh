#!/usr/bin/env bash
# Speech-recognition dataset tools (P02).
#   scripts/asr.sh models              download the pinned faster-whisper weights (asks first)
#   scripts/asr.sh synth [--voice V]   make the synthetic TTS clips (paid; asks first)
#   scripts/asr.sh check [--no-audio]  validate manifest, prompts, consent and audio
#   scripts/asr.sh prompts [--check]   regenerate evals/asr/prompts.csv
#   scripts/asr.sh lexicon [--write|--check]
#   scripts/asr.sh delete --speaker S01   delete everything stored for a speaker (asks first)
source "$(dirname "$0")/lib/common.sh"
[[ $# -ge 1 ]] || die "usage: scripts/asr.sh <models|synth|check|prompts|lexicon|delete> [options]"
ensure_env
load_env
sync_eval_extras
exec uv run --frozen --no-sync orderbol-eval asr "$@"

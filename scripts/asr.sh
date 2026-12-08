#!/usr/bin/env bash
# Speech-recognition dataset tools (P02).
#   scripts/asr.sh models              download the pinned faster-whisper weights (asks first)
#   scripts/asr.sh synth [--voice V]   make the synthetic TTS clips (paid; asks first)
#   scripts/asr.sh check [--no-audio]  validate manifest, prompts, consent and audio
#   scripts/asr.sh prompts [--check]   regenerate evals/asr/prompts.csv
#   scripts/asr.sh lexicon [--write|--check]
#   scripts/asr.sh delete --speaker S01   delete everything stored for a speaker (asks first)
#   scripts/asr.sh live [--yes] [pytest args]   live API smoke tests for every key in .env
#                                      (paid, a few paise per provider; asks first)
source "$(dirname "$0")/lib/common.sh"
[[ $# -ge 1 ]] || die "usage: scripts/asr.sh <models|synth|check|prompts|lexicon|delete|live> [options]"
ensure_env
load_env
if [[ "$1" == "live" ]]; then
  shift
  if [[ "${1:-}" == "--yes" ]]; then
    shift
  else
    read -r -p "Call each API whose key is set in .env (paid, a few paise each)? [y/N] " answer
    [[ "$answer" =~ ^[Yy] ]] || die "cancelled"
  fi
  export LIVE=1 PYTHONIOENCODING=utf-8
  exec uv run --frozen --no-sync pytest evals/tests/asr/test_live_apis.py -v -s -rs -p no:cacheprovider "$@"
fi
sync_eval_extras
exec uv run --frozen --no-sync orderbol-eval asr "$@"

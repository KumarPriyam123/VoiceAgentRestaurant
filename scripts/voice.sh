#!/usr/bin/env bash
# Voice service tools (P06).
#   scripts/voice.sh models          download the pinned Silero VAD model, 2.2 MB from GitHub (asks first)
#   scripts/voice.sh retention       delete calls and recordings older than RETENTION_DAYS
#   scripts/voice.sh live [--yes]    live smoke test of the configured STT and TTS keys
#                                    (paid, a few paise; asks first)
source "$(dirname "$0")/lib/common.sh"
[[ $# -ge 1 ]] || die "usage: scripts/voice.sh <models|retention|live> [options]"
ensure_env
load_env
cmd="$1"
shift
case "$cmd" in
  models)
    if [[ "${1:-}" != "--yes" ]]; then
      read -r -p "Download silero_vad.onnx v6.3 (2.2 MB, MIT) from raw.githubusercontent.com? [y/N] " answer
      [[ "$answer" =~ ^[Yy] ]] || die "cancelled"
    fi
    exec uv run --frozen --no-sync python -m orderbol_voice.models
    ;;
  retention)
    exec uv run --frozen --no-sync python -m orderbol_voice.retention
    ;;
  live)
    if [[ "${1:-}" == "--yes" ]]; then
      shift
    else
      read -r -p "Call the speech APIs whose keys are set in .env (paid, a few paise)? [y/N] " answer
      [[ "$answer" =~ ^[Yy] ]] || die "cancelled"
    fi
    export LIVE=1 PYTHONIOENCODING=utf-8
    exec uv run --frozen --no-sync pytest services/voice/tests/test_live.py -v -s -rs -p no:cacheprovider "$@"
    ;;
  *) die "unknown command: $cmd" ;;
esac

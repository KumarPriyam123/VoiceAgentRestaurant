#!/usr/bin/env bash
# The project's own speech model (P08). Step by step: ml/asr/README.md
#   scripts/finetune.sh sentences [--check]    regenerate ml/asr/sentences.csv
#   scripts/finetune.sh record --speaker T01   record a speaker who agrees to training
#   scripts/finetune.sh delete --speaker T01   delete everything stored for a speaker (asks first)
#   scripts/finetune.sh voices                 speak the sentences with open voices (downloads 330 MB)
#   scripts/finetune.sh prepare                collect and split the clips; refuses leakage
#   scripts/finetune.sh leakage                compare the prepared data with the test set again
#   scripts/finetune.sh train [options]        train, merge and convert (needs a GPU)
#   scripts/finetune.sh smoke                  the same with a tiny random model, on any computer
# Data: data/asr-train (gitignored), or the folder in ASR_TRAIN_DATA.
source "$(dirname "$0")/lib/common.sh"
[[ $# -ge 1 ]] || die "usage: scripts/finetune.sh <sentences|record|delete|voices|prepare|leakage|train|smoke> [options]"
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
data="${ASR_TRAIN_DATA:-data/asr-train}"
cmd="$1"
shift

# Training has packages of its own, apart from the services' lock file.
apart() {
  local requirements="$1"
  shift
  uv run --no-project --python 3.12 --with-requirements "ml/asr/$requirements" python "$@"
}

case "$cmd" in
  sentences | record | delete | prepare | leakage)
    [[ "$cmd" != "record" ]] || sync_eval_extras
    exec uv run --frozen --no-sync orderbol-eval asr-train --data "$data" "$cmd" "$@"
    ;;
  voices) apart requirements-voices.txt ml/asr/synthesize.py --data "$data" "$@" ;;
  train) apart requirements.txt ml/asr/train.py --data "$data" --out "$data/runs/whisper-small-hinglish" "$@" ;;
  smoke)
    tokenizer="$(find data/asr/models -path '*faster-whisper-small*' -name tokenizer.json 2>/dev/null | head -1)"
    [[ -n "$tokenizer" ]] || die "needs Whisper's tokenizer.json: run scripts/asr.sh models first"
    apart requirements.txt ml/asr/smoke.py --tokenizer "$tokenizer"
    ;;
  *) die "unknown command: $cmd" ;;
esac

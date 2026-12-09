#!/usr/bin/env bash
# Menu search maintenance (P03).
#   scripts/search.sh models [--yes]   download the pinned multilingual-e5-small weights
#                                      (~490 MB from huggingface.co; asks first)
#   scripts/search.sh refresh          rebuild search terms and embed dishes whose text
#                                      or model changed (EMBEDDING_PROVIDER; openai is paid)
#   scripts/search.sh query "TEXT"     show what search and resolve return for TEXT
source "$(dirname "$0")/lib/common.sh"
[[ $# -ge 1 ]] || die "usage: scripts/search.sh <models|refresh|query> [options]"
ensure_env
load_env
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
exec uv run --frozen --no-sync python -m orderbol_core.search.cli "$@"

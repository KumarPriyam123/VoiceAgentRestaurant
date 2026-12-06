#!/usr/bin/env bash
# Regenerate README tables from the latest eval results (from P12 on).
source "$(dirname "$0")/lib/common.sh"
exec uv run --frozen orderbol-eval report "$@"

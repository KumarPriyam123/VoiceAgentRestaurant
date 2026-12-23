#!/usr/bin/env bash
# Fill the stack's secrets: own ones are generated once, provider keys come from .env.
#   scripts/aws-secrets.sh        (docs/aws.md has the whole procedure)
source "$(dirname "$0")/lib/common.sh"

ensure_env
uv run --frozen --no-sync python scripts/lib/aws_stack.py secrets

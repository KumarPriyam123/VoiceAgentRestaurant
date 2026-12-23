#!/usr/bin/env bash
# Create the AWS stack, paused: nothing runs yet. Asks before it changes anything.
#   scripts/aws-setup.sh        (docs/aws.md has the whole procedure)
source "$(dirname "$0")/lib/common.sh"

command -v docker >/dev/null || die "docker is not installed"
uv run --frozen --no-sync python scripts/lib/aws_stack.py setup

#!/usr/bin/env bash
# Start the demo on AWS. Asks first: it costs money by the hour.
#   scripts/aws-up.sh        (docs/aws.md has the whole procedure)
source "$(dirname "$0")/lib/common.sh"

command -v docker >/dev/null || die "docker is not installed"
uv run --frozen --no-sync python scripts/lib/aws_stack.py up

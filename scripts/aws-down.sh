#!/usr/bin/env bash
# Pause the demo on AWS: removes services and load balancer, stops the database.
#   scripts/aws-down.sh        (docs/aws.md has the whole procedure)
source "$(dirname "$0")/lib/common.sh"

command -v docker >/dev/null || die "docker is not installed"
uv run --frozen --no-sync python scripts/lib/aws_stack.py down

#!/usr/bin/env bash
# Check infra/aws without an AWS account: format, provider schema, and a plan of the whole
# stack against a pretend AWS (infra/aws/tests). The first run downloads the provider.
#   scripts/infra-check.sh
source "$(dirname "$0")/lib/common.sh"

command -v docker >/dev/null || die "docker is not installed"
tf() {
  MSYS_NO_PATHCONV=1 docker run --rm -v "$(host_path infra/aws):/work" -w /work \
    hashicorp/terraform:1.17.3 "$@"
}
tf fmt -check -recursive -diff || die "run: terraform fmt -recursive"
# A folder that aws-setup.sh connected to the real state is left as it is.
[[ -d infra/aws/.terraform/providers ]] || tf init -backend=false -input=false -no-color
tf validate -no-color
tf test -no-color

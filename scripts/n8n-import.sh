#!/usr/bin/env bash
# Import all versioned OrderBol workflows (n8n/workflows/*.json) into the running
# compose n8n container. Idempotent: re-importing updates workflows by their fixed IDs.
#   scripts/n8n-import.sh              import all workflows (left unpublished)
#   scripts/n8n-import.sh --publish    import and publish all workflows (n8n 2.x CLI)
source "$(dirname "$0")/lib/common.sh"

PUBLISH=0
for arg in "$@"; do
  case "$arg" in
    --publish) PUBLISH=1 ;;
    -h|--help)
      echo "usage: scripts/n8n-import.sh [--publish]"
      exit 0
      ;;
    *) die "unknown option: $arg" ;;
  esac
done

command -v docker >/dev/null || die "docker is not installed"
docker info >/dev/null 2>&1 || die "docker is not running"

ensure_env
load_env

[[ -d n8n/workflows ]] || die "n8n/workflows directory not found"

info "ensuring postgres and n8n are running (recreating n8n if env or mounts changed)"
dc up -d --wait postgres n8n

info "importing workflows from n8n/workflows/ into n8n"
dc exec -T n8n n8n import:workflow --separate --input=/workflows

if [[ "$PUBLISH" == "1" ]]; then
  info "publishing workflows"
  # Publish error-alerts first so workflows referencing it as errorWorkflow resolve cleanly.
  for id in orderbolErrorAlerts01 orderbolStatusNotify1 orderbolDailyDigest01 orderbolCartNudge0001 orderbolCallRetain001; do
    dc exec -T n8n n8n publish:workflow --id="$id"
  done
fi

info "n8n workflow list:"
dc exec -T n8n n8n list:workflow

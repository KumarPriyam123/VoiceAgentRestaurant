#!/usr/bin/env bash
# Import all versioned OrderBol workflows (n8n/workflows/*.json) into the running
# compose n8n container. Idempotent: re-importing updates workflows by their fixed IDs.
#   scripts/n8n-import.sh              import all workflows (left unpublished)
#   scripts/n8n-import.sh --publish    import, and publish all but the cart nudge (n8n 2.x CLI)
#   scripts/n8n-import.sh --publish --with-nudges    publish the cart nudge too
# The nudge stays off by default: a cart reminder is a marketing message, and guests
# have agreed only to their order confirmation and payment link (docs/n8n.md).
source "$(dirname "$0")/lib/common.sh"

PUBLISH=0
NUDGES=0
for arg in "$@"; do
  case "$arg" in
    --publish) PUBLISH=1 ;;
    --with-nudges) NUDGES=1 ;;
    -h|--help)
      echo "usage: scripts/n8n-import.sh [--publish [--with-nudges]]"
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
# MSYS_NO_PATHCONV: Git Bash would rewrite /workflows to a Windows path, and n8n
# then reports "Successfully imported 0 workflows" with exit code 0.
expected="$(find n8n/workflows -maxdepth 1 -name '*.json' | wc -l | tr -d ' ')"
import_log="$(MSYS_NO_PATHCONV=1 dc exec -T n8n n8n import:workflow --separate --input=/workflows 2>&1)" \
  || { printf '%s\n' "$import_log" >&2; die "n8n import failed"; }
printf '%s\n' "$import_log"
grep -q "Successfully imported ${expected} workflow" <<<"$import_log" \
  || die "expected ${expected} workflows to be imported"

if [[ "$PUBLISH" == "1" ]]; then
  info "publishing workflows"
  # Publish error-alerts first so workflows referencing it as errorWorkflow resolve cleanly.
  ids=(orderbolErrorAlerts01 orderbolStatusNotify1 orderbolDailyDigest01 orderbolCallRetain001)
  if [[ "$NUDGES" == "1" ]]; then
    ids+=(orderbolCartNudge0001)
  else
    warn "abandoned-cart-nudge is imported but not published (see docs/n8n.md)"
  fi
  for id in "${ids[@]}"; do
    dc exec -T n8n n8n publish:workflow --id="$id"
  done
fi

info "n8n workflow list:"
dc exec -T n8n n8n list:workflow

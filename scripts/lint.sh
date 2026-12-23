#!/usr/bin/env bash
# ruff, mypy, eslint, tsc, line endings, gitleaks. Exits non-zero on any finding.
source "$(dirname "$0")/lib/common.sh"

GITLEAKS_IMAGE="ghcr.io/gitleaks/gitleaks:v8.30.1"
PY_SRC=(packages/pycommon/src packages/ordering/src services/core/src services/mcp/src services/agent/src services/voice/src evals/src scripts/lib)

info "ruff"
uv run --frozen ruff check .
uv run --frozen ruff format --check .

info "mypy (strict)"
uv run --frozen mypy "${PY_SRC[@]}"

info "eslint"
pnpm -r run lint

info "tsc"
pnpm -r run typecheck

info "line endings (no CRLF in tracked files)"
crlf="$(git ls-files --eol | awk '$2 == "w/crlf" || $1 == "i/crlf" { print $NF }')"
[[ -z "$crlf" ]] || die "CRLF line endings in: $crlf"

info "executable bit on scripts"
not_exec="$(git ls-files -s -- ':(glob)scripts/*.sh' | awk '$1 != "100755" { print $4 }')"
[[ -z "$not_exec" ]] || die "scripts not executable in git (git update-index --chmod=+x): $not_exec"

info "gitleaks (history + working tree)"
# The working tree is scanned through a copy of exactly the files git would see
# (tracked + untracked, minus ignored), so node_modules and .venv are skipped.
snapshot="$(mktemp -d)"
history_dir="$(mktemp -d)"
trap 'rm -rf "$snapshot" "$history_dir"' EXIT
git ls-files -z -co --exclude-standard | xargs -0 -I{} cp --parents -- {} "$snapshot/" 2>/dev/null || true
cp .gitleaks.toml "$snapshot/.gitleaks.toml"
if command -v gitleaks >/dev/null; then
  gitleaks git --no-banner --redact --config .gitleaks.toml .
  gitleaks dir --no-banner --redact --config .gitleaks.toml "$snapshot"
else
  docker info >/dev/null 2>&1 || die "gitleaks needs either a local binary or a running docker"
  # In a git worktree, .git is a file holding a host path the container cannot
  # follow, and gitleaks then scans 0 commits without failing. Scan a local
  # clone of every branch instead.
  history="."
  if [[ -f .git ]]; then
    history="$history_dir/repo"
    git clone --quiet --no-checkout --no-hardlinks . "$history"
    cp .gitleaks.toml "$history/.gitleaks.toml"
  fi
  MSYS_NO_PATHCONV=1 docker run --rm \
    -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0='*' \
    -v "$(host_path "$history"):/repo:ro" "$GITLEAKS_IMAGE" \
    git --no-banner --redact --config /repo/.gitleaks.toml /repo
  MSYS_NO_PATHCONV=1 docker run --rm \
    -v "$(host_path "$snapshot"):/scan:ro" "$GITLEAKS_IMAGE" \
    dir --no-banner --redact --config /scan/.gitleaks.toml /scan
fi

info "lint passed"

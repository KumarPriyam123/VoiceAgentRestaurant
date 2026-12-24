# P00 — Foundation and accounts

**Goal:** a monorepo where every service starts, every guard script works, and CI is green, before any business logic exists.

**Read first:** CLAUDE.md (Architecture, Environment, Commands, Testing rules).

## Build

1. Monorepo layout exactly as in CLAUDE.md. `uv` workspace for `services/core`, `services/mcp`, `services/agent`, `services/voice`, `packages/pycommon`, `evals`. `pnpm` workspace for `apps/web`, `services/gateway`.
2. `infra/docker-compose.yml`: Postgres 17 with pgvector, Redis 7, n8n (own database on the same Postgres), healthchecks, named volumes.
3. Every service: a minimal app with `GET /healthz`, one settings module (pydantic-settings / zod env), JSON logging with `request_id`, a multi-stage Dockerfile running as non-root with a HEALTHCHECK.
4. `packages/pycommon`: settings base, logger, internal bearer-token auth dependency (`INTERNAL_TOKEN_<CALLER>`).
5. Scripts: `dev.sh`, `test.sh` (sets `REQUIRE_PG=1`), `lint.sh` (ruff, mypy, eslint, tsc, gitleaks), `db-reset.sh` (refuses non-localhost DSNs), `eval.sh` and `report.sh` stubs.
6. `.env.example` plus a drift test: every settings field appears in `.env.example` and vice versa, for every service.
7. `.gitattributes` (LF for `*.sh`, `*.py`, Dockerfiles, YAML), `.gitignore` (`.env`, `data/`, recordings, model weights, `evals/results/raw`), `.editorconfig`.
8. GitHub Actions: lint, unit tests, integration tests with a Postgres service container.
9. Fill `docs/HANDOFF.md`, `docs/RETRO.md`, `docs/DECISIONS.md` with the initial state.
10. README skeleton: one-line pitch, "how to run", placeholders for the architecture and eval tables.

## Out of scope

Any business logic, any external API call.

## Decisions

- DECIDE and record: exact versions of Python, Node, uv, pnpm, Postgres image, Redis, n8n.

## Definition of done

- [x] `scripts/dev.sh` from Git Bash starts infra and all six services; every `/healthz` returns 200. _Started again on 2026-12-24: all six answered 200._
- [x] `scripts/test.sh` green locally and in CI. _Every suite it runs, 2026-12-24; CI on each phase branch._
- [x] `scripts/lint.sh` green, including gitleaks. _2026-12-24, 117 commits scanned._
- [x] `scripts/db-reset.sh` refuses `postgresql://u:p@db.example.com/x` (test). _`tests/test_db_reset_guard.py`._
- [x] Removing one key from `.env.example` makes the drift test fail (prove it, then restore). _`tests/test_env_drift.py`: `test_drift_detects_a_removed_key`._
- [x] A DB test that would skip makes `scripts/test.sh` fail when `REQUIRE_PG=1` (test). _`packages/pycommon/tests/test_pytest_pg.py`._
- [ ] n8n opens at `localhost:5678`. _Checked on another port only: here 5678 belongs to another project, so `N8N_HOST_PORT` is 45678, and n8n opens there._

## Failure mode guarded against

Environment drift and silent green: secrets committed, `.env.example` out of sync, DB tests skipping and still passing, CRLF scripts failing inside containers. Each has a test or a lint step above.

## Verify by hand

Run `scripts/dev.sh` on Windows in Git Bash, not only in CI.

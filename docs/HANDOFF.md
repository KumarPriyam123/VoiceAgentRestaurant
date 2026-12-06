# HANDOFF

## Current state

**P00 — Foundation** is complete on branch `phase/p00-foundation` (not yet merged to `main`, not yet pushed: no GitHub remote exists).

- Monorepo: `uv` workspace (`packages/pycommon`, `services/{core,mcp,agent,voice}`, `evals`) and `pnpm` workspace (`apps/web`, `services/gateway`).
- Every service has `GET /healthz`, one settings module, JSON logs with `request_id` (phone numbers masked), and a multi-stage non-root Dockerfile with a HEALTHCHECK. Python services also have `GET /readyz` (core checks Postgres).
- `pycommon`: settings base, JSON logging, request-context middleware, internal bearer auth (`INTERNAL_TOKEN_<CALLER>`), and a pytest plugin that turns skipped Postgres tests into failures when `REQUIRE_PG=1`.
- Core has `GET /internal/whoami` (accepts gateway, mcp, agent, voice tokens) to prove internal auth wiring. No business logic yet.
- `infra/docker-compose.yml`: Postgres 17 + pgvector, Redis 7, n8n (its own `n8n` database and role on the same Postgres). An init script also creates `orderbol_test`.
- Scripts: `dev.sh`, `test.sh`, `lint.sh`, `db-reset.sh`, `eval.sh` and `report.sh` (the last two exit 3 with "not implemented yet" until their phases).
- Tests: `.env.example` drift (Python settings, TS zod schemas, compose variables), db-reset guard, repo hygiene (LF, gitignore, exec bit, Dockerfile rules), REQUIRE_PG guard.
- CI: `.github/workflows/ci.yml` (lint, test with a Postgres service container, docker build of all six images). **Never run**: needs the private GitHub repo.

## How to run

```bash
scripts/dev.sh            # creates .env on first run, starts infra + services, prints health table
DEV_DETACH=1 scripts/dev.sh   # same, but return instead of following logs
scripts/dev.sh stop       # stop services;  scripts/dev.sh down  also stops infra
scripts/test.sh           # starts compose Postgres, runs pytest (REQUIRE_PG=1) and vitest
scripts/lint.sh           # gitleaks runs from its Docker image if no local binary
scripts/db-reset.sh       # DATABASE_URL from .env; refuses non-loopback hosts
```

Service logs while `dev.sh` runs: `.run/logs/<service>.log`. Build an image: `docker build -f services/core/Dockerfile -t orderbol-core .` (context is always the repo root).

## Hazards in play

- **Port 5678 on this machine** is held by another project's n8n container (`infra-n8n-1`). This checkout's local `.env` sets `N8N_HOST_PORT=55678`; `.env.example` keeps 5678. Stop the other container to use 5678.
- **Ports 5432 and 5433** are taken by local Postgres installs, so compose Postgres is on **55432** and Redis on **56379**.
- **CRLF from Python on Windows**: `Path.write_text()` writes CRLF. Write generated files with `newline="\n"`. `lint.sh` and `tests/test_repo_hygiene.py` fail on CRLF in the working tree.
- **FastAPI + `from __future__ import annotations`**: route annotations that reference closure-scoped dependencies (e.g. `auth.require(...)`) silently become query parameters (422). Route modules must not use the future import.
- **Postgres init scripts run once.** If `infra/postgres/init` changes or fails, recreate the volume: `docker compose -f infra/docker-compose.yml --env-file .env down -v` (destroys local data).
- **Environment precedence**: real environment variables win over `.env` (CI relies on this for `TEST_DATABASE_URL`). `test.sh` always forces `REQUIRE_PG=1`.
- **pnpm 11 blocks dependency install scripts** unless listed under `allowBuilds` in `pnpm-workspace.yaml`.
- `next dev` writes `apps/web/AGENTS.md` on every run; it is gitignored as framework output.
- `npm` commands fail at the repo root with `EBADDEVENGINES` (Node 24 pin); use `pnpm`, or run `npm view` elsewhere.

## Next

**P01 — Order engine and menu data** (`docs/phases/P01-order-engine.md`). Before starting: merge `phase/p00-foundation` into `main`, create the private GitHub repo, push, and confirm CI is green.

## Later

- shadcn/ui init when the first real UI lands (P06 call page / P10 console); Auth.js in P10.
- `REDIS_URL` setting when the outbox relay lands (P09/P10).
- Container HEALTHCHECK probes write an access-log line every 10 s; log `/healthz` at DEBUG if it gets noisy.
- Type-check test code with mypy (needs per-package runs; duplicate `test_app.py` module names).
- Add shellcheck to `lint.sh`.
- Planned upgrades to evaluate deliberately: pnpm 12, uv 0.13, TypeScript 7 (blocked on typescript-eslint).

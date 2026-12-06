# RETRO

One entry per real problem. This file feeds the README's "what broke" section and interview answers.

| Date | Phase | Problem | Root cause | Fix | Lesson |
|---|---|---|---|---|---|
| 2026-12-06 | P00 | `/internal/whoami` returned 422 instead of 401/200 | `from __future__ import annotations` turned `Annotated[str, Depends(auth.require(...))]` into a string FastAPI could not resolve (`auth` is closure-scoped), so it became a required query parameter | Removed the future import from route modules; docstring explains why | Test the 401 path, not only the happy path; avoid PEP 563 in FastAPI route modules |
| 2026-12-06 | P00 | Generated files had CRLF in the working tree although git stored LF | Python `Path.write_text()` on Windows translates `\n` to `\r\n`; `.gitattributes` only normalises the index | Stripped CRs; ruff `line-ending = "lf"`; `lint.sh` and a hygiene test now fail on `w/crlf` | Check the working-tree column of `git ls-files --eol`, not just the index |
| 2026-12-06 | P00 | Compose Postgres stuck unhealthy on first start | `CREATE DATABASE ... OWNER CURRENT_USER` is invalid in Postgres 17; the init script aborted half way and left an initialised volume, so init never re-ran | Dropped the OWNER clause; recreated the fresh volume | Init scripts run once: a failure needs `down -v`. Run them against the real image before relying on them |
| 2026-12-06 | P00 | n8n could not bind 5678; 5432/5433 already in use | Another project's n8n container and two local Postgres installs on the dev machine | Postgres 55432, Redis 56379, `N8N_HOST_PORT` overridable; compose project `name: orderbol` avoids clashing with other `infra/` projects | Never assume default ports are free; make host ports config |
| 2026-12-06 | P00 | Every test module importing `TestClient` errored at collection | Starlette 1.10 deprecates httpx in `TestClient`; `filterwarnings = error` turned the warning fatal | Switched to `httpx2` | Warnings-as-errors surfaces dependency deprecations on day one, when they are cheap |
| 2026-12-06 | P00 | First commit carried a tool attribution trailer | Tool default conflicted with CLAUDE.md rule 5 (no AI tool names in commits) | Amended before any push | Project rules override tool defaults; check the first commit |
| 2026-12-06 | P00 | Exec-bit check flagged `scripts/lib/common.sh` | Git pathspec `scripts/*.sh` matches across `/` | Use `:(glob)scripts/*.sh` | Git pathspecs are not shell globs |
| 2026-12-06 | P00 | `pnpm install` failed with `ERR_PNPM_IGNORED_BUILDS` for esbuild | pnpm 11 blocks dependency install scripts by default | `allowBuilds: { esbuild: true }` in `pnpm-workspace.yaml` | Allow-list build scripts explicitly; it is a supply-chain control |

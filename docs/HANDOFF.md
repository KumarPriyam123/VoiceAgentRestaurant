# HANDOFF

## Current state

**P01 — Order engine and menu data** is complete on branch `phase/p01-order-engine` (P00 is merged into local `main`; nothing is pushed: no GitHub remote exists yet).

P00 foundation (unchanged): uv + pnpm workspaces, six services with `/healthz`, JSON logs with request ids and phone masking, per-caller internal tokens, compose infra (Postgres 17 + pgvector, Redis 7, n8n), scripts, drift/guard/hygiene tests, CI workflow (never run).

P01 adds, all in `services/core`:

- **Schema** (`schema.py`, Alembic migration `0001`): restaurants, tables, categories, menu items, option groups and options, carts and lines, orders and lines (price snapshot), per-day order counters, calls, transcript turns, `events_outbox`, `processed_webhooks`. All in schema `app`; money columns are integer paise with CHECK constraints (e.g. `total = subtotal + tax + packaging`).
- **Seed** (`seed/chulha.yaml`, loader `orderbol_core.seed`): Chulha & Co., 12 tables, 8 categories, 77 items with Devanagari names, 3–6 aliases, veg/Jain flags, spice level, listed allergens, and options (half/full, regular/large, spice level, add-ons with price deltas, a required sweet/salted/mixed choice for lime soda).
- **Domain** (`domain/`, pure): pricing (`resolve_options`, `compute_totals`, tax rounded half up), HMAC confirmation tokens with key rotation, order transition table and order numbers, read-back text in English and Hindi.
- **Store** (`store/`): cart engine with row locks and versioning, read-back + token, `place_order` (idempotent, version- and token-checked, price snapshot), order transitions, availability, transactional outbox.
- **Internal API** (`api/`): `GET /menu`, `GET /menu/items/{id}`, `PATCH /menu/items/{id}/availability` (gateway), `POST /carts`, `GET /carts/{id}`, `POST/PATCH/DELETE /carts/{id}/lines…`, `PUT /carts/{id}/note`, `POST /carts/{id}/confirmation`, `POST /orders` (201 new, 200 replay), `GET /orders/{id}`, `POST /orders/{id}/transitions` (gateway). OpenAPI at `/openapi.json`. Errors: `{"error": {"code", "message", "details"}}`.
- **Scripts**: `db-reset.sh` and `dev.sh` now run `alembic upgrade head` and the seed (both idempotent). `ensure_env` appends keys new in `.env.example` to an existing `.env`.

Definition of done, each proven by a test in `services/core/tests/`:

| DoD item | Test |
|---|---|
| Property test: total = Σ lines + tax + packaging, all integers | `test_pricing.py::test_total_is_lines_plus_tax_plus_packaging` (hypothesis, 300 carts) |
| 20 parallel `place_order`, same key → 1 order; different keys → 1 order, rest 409 | `test_concurrency.py` (also: same key on two carts, 20 parallel adds lose nothing) |
| Token rejected after any cart change and after TTL | `test_api_orders.py::test_token_rejected_after_any_cart_change`, `::test_token_expires_after_ttl` |
| Stale order transition → 409 | `test_api_orders.py::test_stale_transition_returns_409` |
| Outbox row iff commit | `test_outbox.py` (plain rollback, and failures injected after the event was written in `place_order` and `add_line`) |
| Seed loads; `GET /menu` has every item with Hindi names and options | `test_seed.py`, `test_api_menu.py::test_get_menu_returns_every_item_with_hindi_names_and_options` |
| Injection note stored verbatim, changes nothing | `test_api_carts.py::test_injection_note_is_stored_verbatim_and_changes_nothing` |

## How to run

```bash
scripts/dev.sh            # creates/extends .env, starts infra, migrates + seeds, starts services
DEV_DETACH=1 scripts/dev.sh   # same, but return instead of following logs
scripts/dev.sh stop       # stop services;  scripts/dev.sh down  also stops infra
scripts/test.sh           # compose Postgres + pytest (REQUIRE_PG=1) + vitest; ~2.5 min
scripts/lint.sh           # ruff, mypy strict, eslint, tsc, CRLF, exec bit, gitleaks
scripts/db-reset.sh       # drop + recreate local DB, migrate, seed; refuses non-loopback hosts
uv run python -m orderbol_core.seed            # re-apply the seed (DATABASE_URL)
uv run alembic -c services/core/alembic.ini upgrade head
```

Inside the core image: `alembic -c /app/core/alembic.ini upgrade head` and `python -m orderbol_core.seed --file /app/core/seed/chulha.yaml`.

Try the API: core's Swagger UI at `http://127.0.0.1:8001/docs`; every route needs `Authorization: Bearer <INTERNAL_TOKEN_...>` from `.env`.

## Hazards in play

- **Use `127.0.0.1`, not `localhost`, for local DSNs and service URLs** on Windows: `localhost` tries `::1` first and costs ~2 s per new connection. `.env.example` now uses `127.0.0.1`; an older `.env` may still say `localhost` (edit it by hand: `ensure_env` never rewrites existing values).
- **Confirmation key rotation**: add `k2:<secret>` to `CONFIRM_TOKEN_KEYS`, set `CONFIRM_TOKEN_ACTIVE_KID=k2`, restart core, and remove `k1` only after `CONFIRM_TOKEN_TTL_SECONDS` has passed. Secrets must be ≥ 32 bytes; core refuses to start otherwise.
- **Re-seeding** keeps staff-set availability, updates prices, deletes options removed from the YAML and marks removed items unavailable. A cart line whose option was deleted makes that cart return 409 `OPTIONS_CHANGED` until the line is removed.
- **Port 5678 on this machine** is held by another project's n8n container (`infra-n8n-1`); this checkout's `.env` uses `N8N_HOST_PORT=55678`. Postgres is on 55432 and Redis on 56379.
- **CRLF from Python on Windows**: `Path.write_text()` writes CRLF; use `write_bytes` or `newline="\n"`. Edit shell scripts directly, never via escaped Python strings.
- **FastAPI + `from __future__ import annotations`**: route modules (`main.py`, `api/routes.py`) must not use the future import.
- **Postgres init scripts run once**; a broken init needs `down -v` (destroys local data).
- **Windows console encoding**: printing `₹` or Devanagari from Python needs `PYTHONIOENCODING=utf-8`.
- Real environment variables win over `.env`; `test.sh` forces `REQUIRE_PG=1`. The test fixtures refuse a test database whose name does not end in `_test`.
- pnpm 11 `allowBuilds`; `next dev` writes a gitignored `apps/web/AGENTS.md`; `npm` fails at the repo root (`EBADDEVENGINES`).

## Next

**P02 — Speech-recognition baseline** (`docs/phases/P02-asr-baseline.md`). Before starting: merge `phase/p01-order-engine` into `main`; create the private GitHub repo, push, and confirm CI is green (CI has never run).

## Later

- Tighten cart/order callers to the services that really call them once the agent graph is fixed (P05).
- `menu_items.embedding` (pgvector) and fuzzy search: P03.
- Calls and transcript-turn API, recording notice and retention deletion (I7): with the voice phases.
- Outbox relay to Redis/n8n (`published_at`, `attempts` are ready), `REDIS_URL` setting: P09/P10.
- Cart `abandoned` status is in the schema but nothing sets it yet (needs a scheduled job in n8n, not an in-process scheduler).
- `phone_hash` is accepted on carts but nothing computes it yet (gateway, P09); decide salt/pepper then.
- Faster DB tests: the per-test reset (truncate, seed upsert, fresh engines) dominates core test time.
- shadcn/ui and Auth.js (P10); mypy over test code; shellcheck in `lint.sh`; deliberate upgrades (pnpm 12, uv 0.13, TypeScript 7).

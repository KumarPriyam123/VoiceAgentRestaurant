# n8n Automations (`n8n/workflows/`)

Scheduled jobs and event-driven messaging run in n8n (never inside a Python or Node web worker). Every business rule — abandoned-cart eligibility, recorded WhatsApp consent (I7), pricing (I2), HMAC verification, and deduplication (I8) — lives in `services/core` and `services/gateway` so it is covered by automated tests.

Workflow JSON files in `n8n/workflows/` contain **zero secrets or credentials**. All tokens, URLs, and HMAC keys come from environment variables injected into the n8n container by `infra/docker-compose.yml` from `.env`.

---

## Workflows

| File | Workflow ID | Trigger | Calls |
|---|---|---|---|
| `order-status-notify.json` | `orderbolStatusNotify1` | `POST /webhook/order-status-notify` (HMAC-signed from core outbox relay) | Verifies `X-OrderBol-Signature`, filters to `accepted`, `preparing`, `ready`, `cancelled`, signs + POSTs `gateway /internal/notify` |
| `daily-digest.json` | `orderbolDailyDigest01` | Cron `0 23 * * *` (`Asia/Kolkata`) | `core GET /reports/daily` (`INTERNAL_TOKEN_N8N`) → formats summary → signs + POSTs `gateway /internal/notify` |
| `abandoned-cart-nudge.json` | `orderbolCartNudge0001` | Cron `*/15 * * * *` (`Asia/Kolkata`) | `core GET /carts/abandoned?min_age_minutes=20` → signs + POSTs `gateway /internal/notify` (`abandoned-cart:<cart_id>`) |
| `error-alerts.json` | `orderbolErrorAlerts01` | `Error Trigger` (set as `errorWorkflow` on the other workflows) | Formats error details (no phone numbers) → signs + POSTs `gateway /internal/notify` |
| `call-retention.json` | `orderbolCallRetain001` | Cron `30 3 * * *` (`Asia/Kolkata`) | `voice POST /internal/retention` (`INTERNAL_TOKEN_N8N`) to enforce `RETENTION_DAYS` (I7) |

---

## Environment variables (`.env`)

`scripts/dev.sh` automatically populates random values for `__INTERNAL_TOKEN_N8N__` and `__N8N_WEBHOOK_SECRET__`. After editing `.env`, recreate the n8n container (`docker compose -f infra/docker-compose.yml --env-file .env up -d --force-recreate n8n`) because Docker Compose reads `env_file` only at container creation.

| Key | Purpose | Required for local dry-run? |
|---|---|---|
| `INTERNAL_TOKEN_N8N` | Least-privilege bearer token for n8n → core (`/reports/daily`, `/carts/abandoned`) and voice (`/internal/retention`) | Auto-generated |
| `N8N_WEBHOOK_SECRET` | Shared HMAC-SHA256 secret for `X-OrderBol-Signature` on core → n8n and n8n → gateway `/internal/notify` | Auto-generated |
| `N8N_ORDER_STATUS_WEBHOOK_URL` | Set to `http://127.0.0.1:${N8N_HOST_PORT}/webhook/order-status-notify` to let core's outbox relay push status transitions to n8n | Optional |
| `N8N_CORE_URL` / `N8N_GATEWAY_URL` / `N8N_VOICE_URL` | Host URLs reached from inside the n8n container (defaults use `host.docker.internal`) | Pre-filled |
| `WHATSAPP_STATUS_TEMPLATE` / `WHATSAPP_NUDGE_TEMPLATE` / `WHATSAPP_DIGEST_TEMPLATE` | Approved Meta WhatsApp utility template names (`en`) | Pre-filled |
| `OWNER_WHATSAPP_PHONE` | Optional owner phone (E.164 digits) to receive `daily_digest` on WhatsApp | Optional |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | Optional Telegram Bot credentials for owner daily digest and workflow `error-alerts` | Optional |

In `APP_ENV=dev`, if WhatsApp or Telegram credentials are not configured yet, `gateway /internal/notify` still verifies HMAC, deduplicates in Postgres, logs the structured event (with phones masked), and responds `200 {"status": "dry_run"}` so workflows can be tested end to end locally. In `APP_ENV=prod`, missing providers return `503`.

### Approved WhatsApp utility templates (when going live)
1. `order_status_update` (`en`): 3 body variables — `{{1}}` order number, `{{2}}` new status (`accepted`/`preparing`/`ready`/`cancelled`), `{{3}}` location (`Table N` or `Takeaway pickup`).
2. `abandoned_cart_nudge` (`en`): 2 body variables — `{{1}}` item count, `{{2}}` cart total (`₹...`).
3. `daily_digest` (`en`): 2 body variables — `{{1}}` business date, `{{2}}` summary line.

---

## Importing and running workflows locally

1. Start the local stack:
   ```bash
   scripts/dev.sh
   ```
2. Import all workflows into n8n (and optionally publish them so webhooks and schedules go live):
   ```bash
   scripts/n8n-import.sh --publish
   ```
3. To test `order-status-notify` end to end from core's outbox relay, set `N8N_ORDER_STATUS_WEBHOOK_URL=http://127.0.0.1:${N8N_HOST_PORT}/webhook/order-status-notify` in `.env` and restart `core`.
4. To test a single workflow immediately from the n8n container CLI:
   ```bash
   docker compose -f infra/docker-compose.yml --env-file .env exec -T n8n \
     n8n execute --id=orderbolDailyDigest01
   ```
5. Re-importing into a fresh empty n8n database (`docker volume rm orderbol_n8ndata` or fresh Postgres `n8n` schema) is safe and idempotent via `scripts/n8n-import.sh --publish`.

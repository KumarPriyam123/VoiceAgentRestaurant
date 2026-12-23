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
| `N8N_ORDER_STATUS_WEBHOOK_URL` | Lets core's outbox relay push status transitions to n8n. Write the port out, for example `http://127.0.0.1:5678/webhook/order-status-notify` (use your `N8N_HOST_PORT`): the scripts do not expand `${...}` in `.env` | Optional |
| `N8N_CORE_URL` / `N8N_GATEWAY_URL` / `N8N_VOICE_URL` | Host URLs reached from inside the n8n container (defaults use `host.docker.internal`) | Pre-filled |
| `WHATSAPP_STATUS_TEMPLATE` / `WHATSAPP_NUDGE_TEMPLATE` / `WHATSAPP_DIGEST_TEMPLATE` | Approved Meta WhatsApp template names (`en`) | Pre-filled |
| `OWNER_WHATSAPP_PHONE` | Optional owner phone (E.164 digits) to receive `daily_digest` on WhatsApp | Optional |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | Optional Telegram Bot credentials for owner daily digest and workflow `error-alerts` | Optional |

In `APP_ENV=dev`, if WhatsApp or Telegram credentials are not configured yet, `gateway /internal/notify` still verifies HMAC, deduplicates in Postgres, logs the structured event (with phones masked), and responds `200 {"status": "dry_run"}` so workflows can be tested end to end locally. In `APP_ENV=prod`, missing providers return `503`.

### WhatsApp templates to get approved (when going live)
1. `order_status_update` (`en`, utility): 3 body variables — `{{1}}` order number, `{{2}}` new status (`accepted`/`preparing`/`ready`/`cancelled`), `{{3}}` location (`Table N` or `Takeaway pickup`).
2. `abandoned_cart_nudge` (`en`, **marketing**; see below): 2 body variables — `{{1}}` item count, `{{2}}` cart total (`₹...`).
3. `daily_digest` (`en`, utility): 2 body variables — `{{1}}` business date, `{{2}}` summary line.

### The cart nudge is off until guests agree to reminders

Meta classes a cart reminder as a [marketing message](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing). Guests currently agree to one thing, on the page and by voice: their order confirmation and payment link. Core checks that a WhatsApp consent is recorded, but that consent does not cover reminders (I7). So `scripts/n8n-import.sh --publish` leaves `abandoned-cart-nudge` unpublished; `--with-nudges` turns it on. Before using it with a real WhatsApp number, ask for reminders separately and store that answer.

---

## Importing and running workflows locally

1. Start the local stack:
   ```bash
   scripts/dev.sh
   ```
2. Import all workflows into n8n, and publish them so webhooks and schedules go live:
   ```bash
   scripts/n8n-import.sh --publish
   ```
   Publishing turns on the schedules, including `call-retention`, which **deletes** calls and recordings older than `RETENTION_DAYS`. Without `--publish` the workflows are only loaded. Running the script again updates the same five workflows.
3. To send order status changes from core's outbox relay, set `N8N_ORDER_STATUS_WEBHOOK_URL` in `.env` (see the table above) and restart `core`.
4. To run a scheduled workflow now, press **Execute workflow** in the editor (it starts from the `Run Now` node), or use the CLI. The running n8n already holds the default task-broker port, so the CLI needs another one:
   ```bash
   docker compose -f infra/docker-compose.yml --env-file .env exec -T -e N8N_RUNNERS_BROKER_PORT=5690 n8n \
     n8n execute --id=orderbolDailyDigest01
   ```
   `order-status-notify` starts only from its signed webhook, and `error-alerts` only when a published workflow fails.

### Trying it without touching your own stack

A second compose project has its own empty Postgres and n8n. Real environment variables win over `.env`, so nothing needs editing:

```bash
export COMPOSE_PROJECT_NAME=orderbol-check POSTGRES_HOST_PORT=45532 REDIS_HOST_PORT=46479 N8N_HOST_PORT=45778
scripts/n8n-import.sh --publish
docker compose -f infra/docker-compose.yml --env-file .env down -v   # deletes only orderbol-check
```

---

## What happens when something fails

| Case | Result |
|---|---|
| n8n is down | Core's relay retries the status change with backoff (10 attempts, about 5 minutes), then leaves the row unpublished with its `last_error` |
| The same event arrives twice | One message: the gateway records `event_id` in core before it sends |
| A signature is missing or wrong | The workflow fails, n8n answers 500, nothing is sent, and `error-alerts` runs |
| WhatsApp or Telegram is not configured in prod | 503 before the event is recorded, so a retry after the fix still sends |
| The provider fails after the event is recorded | The message is **not** sent again (at most once); the failed execution raises an error alert |
| The gateway is down | Error alerts go through the gateway too, so none arrive; the failed execution shows only in n8n |

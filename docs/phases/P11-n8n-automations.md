# P11 — n8n automations

**Goal:** scheduled and event-driven messaging run in n8n, with every rule that matters still tested in code.

**Read first:** CLAUDE.md (I7, I8, scheduler hazard); current n8n docs.

## Build

Each workflow is exported to `n8n/workflows/*.json`; credentials come from env, never the JSON.

1. `order-status-notify`: HMAC-signed webhook from the outbox relay → status filter → gateway `/internal/notify` (HMAC) → WhatsApp template.
2. `daily-digest`: cron 23:00 IST → core `/reports/daily` → message to the owner.
3. `abandoned-cart-nudge`: every 15 min → core lists carts abandoned for 20+ min with a consented phone and no order → at most one nudge per cart (idempotency key) → template.
4. `error-alerts`: Error Trigger → email or Telegram to Kumar.
5. `scripts/n8n-import.sh` to load workflows into a fresh n8n; `docs/n8n.md` for credentials setup.

## Out of scope

Business rules inside n8n: eligibility, prices and consent checks live in core endpoints.

## Definition of done

- [x] Each workflow runs against the local stack. (Messages were dry runs: no WhatsApp or Telegram credentials yet.)
- [x] Replaying the same trigger sends one message (test via replay).
- [ ] No nudge goes to a cart without recorded consent (test on the core endpoint). (The test passes, but the recorded consent covers only the order confirmation and payment link, not reminders; the nudge is off until that is settled.)
- [x] Workflows re-import cleanly into an empty n8n.

## Failure mode guarded against

Duplicate or unconsented messages, and business logic drifting into n8n where tests can't reach it.

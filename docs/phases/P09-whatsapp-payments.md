# P09 — WhatsApp and payment links

**Goal:** every placed order is confirmed on WhatsApp with a test-mode payment link, and payment updates the order exactly once.

**Read first:** CLAUDE.md (I6, I7, I8, WhatsApp hazards); current WhatsApp Cloud API docs (Graph API version, webhooks, templates, 24-hour window); Razorpay payment links and webhook docs.

## Build

1. Gateway WhatsApp client (pinned Graph API version). Webhook `GET` verification and `POST` with `X-Hub-Signature-256` checked on the raw body; dedupe on message id via `processed_webhooks`.
2. Inbound: "status" → order status reply (inside the 24-hour window); "help" → staff handoff.
3. Outbound after an order: the approved `order_confirmation` utility template (order number, total, pickup/table, payment-link button). Never attempt free-form text outside the 24-hour window.
4. Phone capture and consent: web call asks for the WhatsApp number with an explicit checkbox; voice asks for it and reads the digits back for confirmation. Store hashed for lookup and encrypted for sending; mask everywhere in logs.
5. Razorpay test mode: create a payment link when an order is placed (amount from the engine, reference = order number, expiry). Webhook `payment_link.paid` → verify `X-Razorpay-Signature` → core marks paid idempotently → outbox → WhatsApp "payment received".
6. Outbox relay (core → Redis and gateway) with retry and backoff; consumers idempotent.

## Out of scope

Real payments, refunds, n8n workflows (P11).

## Definition of done

- [ ] Real WhatsApp messages reach a registered test phone for "placed" and "paid".
- [ ] Replaying the same webhook (WhatsApp or Razorpay) changes state once (tests).
- [ ] A bad signature returns 401 and changes nothing (tests).
- [ ] Outside the 24-hour window only the template path is used (test).
- [ ] No phone number appears unmasked in logs (test on log output).

## Failure mode guarded against

Unverified or duplicated webhooks changing order or payment state, and messages Meta rejects because they break the 24-hour rule.

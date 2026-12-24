# HANDOFF


## Start here

State on 2026-12-24. Work on branch **`phase/p15-phone-line`**: it was cut from `phase/p08-whisper-finetune` and contains every phase. Each phase branch was cut from the one before it (P02 → P03 → … → P07 → P09 → … → P14 → P08 → P15), so they merge into `main` in that order. Everything that can be built without the owner is built; what is left needs a person, a key, an account or money ("Next"). `main` has P00, P01 and the first part of P02. No pull request is open.

| Phase | Code | What is open, and who can close it |
|---|---|---|
| P00, P01 | Done | Nothing |
| P02 speech-recognition baseline | Built; synthetic set measured | Owner: 150+ real recordings from 5+ consenting speakers, then the choice of engine |
| P03 menu search | Built and measured | Owner: `OPENAI_API_KEY` and an OK for the embedding comparison (under $0.001) |
| P04 MCP server | Built and tested | Owner: one check by hand in a desktop client (`docs/mcp.md`) |
| P05 order agent | Built, tested with a scripted model | Owner: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and an OK for at most $11.17 per provider |
| P06 voice pipeline A | Built, tested with fake engines | Owner: the P05 keys, ten live calls, a video, the choice of engines |
| P07 voice pipeline B | Built, tested against a fake realtime API | Owner: `OPENAI_API_KEY`, an OK for realtime spend, ten scripted calls per pipeline |
| P08 Whisper fine-tune | Built and tried with a tiny random model; nothing trained | Owner: P02's recordings, training recordings from other speakers, a run on Kaggle (`ml/asr/README.md`) |
| P09 WhatsApp & payment links | Built, tested with fakes + real Postgres & Redis | Owner: WhatsApp Business test number + templates, Razorpay test keys, stable tunnel (DoD box 1) |
| P10 staff console & live kitchen screen | Built, tested with fakes + real Postgres & Redis | Owner: Google OAuth client + staff email allowlists for live sign-in check in a browser |
| P11 n8n automations | Done, run on a real n8n with dry-run messages | Owner: WhatsApp templates and an optional Telegram bot, to see real messages |
| P12 tracing, cost and eval reports | Built and tested | Owner, optional: Langfuse keys for a hosted view of the calls |
| P13 AWS deployment | Written and checked without an AWS account | Owner: an AWS account, a domain, an OK for about $0.18 an hour; then the first run in `docs/aws.md` |
| P14 public demo & portfolio | Built and tested | Owner: Turnstile keys, a privacy contact address, a friend's order, the video (`docs/demo-script.md`) |
| P15 phone line | Built, tested against a fake provider that follows Exotel's protocol | Owner: an Exotel account with verified identity, a number, a first call (`docs/phone.md`) |

To check that the machine works before changing anything: start Docker Desktop, install the pinned dependencies (`uv sync --all-packages --frozen` and `pnpm install --frozen-lockfile`; repeat after switching branches), then `scripts/test.sh` (about 12 minutes; starts Postgres and Redis; expect 961 passed and 10 skipped with the eval extras installed, web 43, gateway 65 + 1 opt-in live test) and `scripts/lint.sh`.

**A question about Sarvam's terms, for Kumar.** The terms in force since 29 July 2026 (version 2.0, section 10.5 a, https://www.sarvam.ai/terms-of-service, read 2026-12-24) forbid using the service's output "to directly or indirectly develop, train, test, fine-tune" a speech model or another AI system. P08 therefore trains on nothing from Sarvam. But P02's synthetic test set is 600 clips made with Sarvam's voices and used to test speech engines, and its results are in the README. Whether that is allowed is for Kumar to settle: ask Sarvam for a written yes, or make the set again with a voice under an open licence (Kokoro, as in `ml/asr/synthesize.py`) and measure again. This is a reading of the text, not legal advice.

## P15: phone line

Built on branch `phase/p15-phone-line` (cut from `phase/p08-whisper-finetune`). **No real call has been made.** Setup, rules and what to check on the first call: `docs/phone.md`.

- **The line** (`services/voice`, `/ws/phone`): Exotel's two-way media stream becomes an ordinary call of pipeline A. Off until `PHONE_STREAM_KEY` and `PHONE_STREAM_TOKEN` are set. PCM or mu-law at 8 kHz, PCM at 16 kHz; any other format ends the call with a line in the log.
- **WhatsApp**: after the order the agent offers the number that is calling. It is stored only after a yes to a question that was heard to its end. The same rule now also holds for a number the guest says, which was a gap since P09.
- **Public demo**: phone calls use one invite code (`PHONE_INVITE_CODE`) and its budget.
- **Call log**: `line` is `browser` or `phone`; filter in the owner's console, `GET /calls?line=phone`. Migration 0009.
- **Recognition**: `scripts/eval.sh asr --phone` scores the clips as they sound by phone. A table of its own in the README, once there is a run.
- **`scripts/e2e.sh --phone`**: a whole order by phone through the six real services.

| DoD item | Status | Evidence (2026-12-24) |
|---|---|---|
| A real call with an order and a WhatsApp confirmation | **Not done** | Needs a number. `scripts/e2e.sh --phone` passed with a fake provider |
| Latency and dish-name error, phone against browser | **Not done** | The tools are tested; there is no real call and no evaluation run |

Not verified: Exotel's real behaviour (which sound format it sends, how punctual its marks are), echo from a loudspeaker, the documents Exotel asks for.

## P08: the project's own speech model

Built on branch `phase/p08-whisper-finetune` (cut from `phase/p14-demo-portfolio`). **No model has been trained**: there are no recordings yet, neither for the test nor for training. Runbook: `ml/asr/README.md`; model card with the open fields: `ml/asr/MODEL_CARD.md`.

- **Data** (`ml/asr/data.yaml`): two open corpora, 555 order sentences of their own spoken by four openly licensed voices, and recordings of people who agree to training. The loader refuses a licence that is not on its list.
- **Leakage check** (`scripts/finetune.sh prepare` and `leakage`): refuses the data if a test speaker, a test sentence (in either script, compared in P02's normal form) or a test recording is in it. Whole speakers are held out for validation.
- **Recording for training** (`scripts/finetune.sh record --speaker T01`): a consent text of its own, because P02's promises that recordings are never used for training. Test speakers are turned away.
- **Training** (`ml/asr/train.py`, notebook for Kaggle): LoRA on whisper-small, augmentation (speed, room noise, phone line), merge, CTranslate2 with 8-bit weights. `scripts/finetune.sh smoke` runs all of it on a CPU with a tiny random model.
- **Use**: engine `whisper-small-hinglish` in the P02 harness, left out until trained, results tied to the SHA-256 of the weights; `VOICE_STT=local` in pipeline A.

| DoD item | Status | Evidence (2026-12-24) |
|---|---|---|
| Before/after table on the same test set | **Not done** | Needs the recordings and a trained model |
| Leakage check script | Done | `evals/tests/asr/test_training.py`: each kind of leak is found, a clean set passes |
| Model selectable in pipeline A; one live order with it | **Half** | Selectable and tested with a fake model; no order, there is no model |
| Model card complete | **Not done** | Written, results and amounts open |

Not verified: anything on Kaggle or a GPU, the download and reading of the real corpora (the readers were tested on small files in the same layout), the Kokoro voices, the speed of the model on this laptop. Base whisper-small took 4.9 s for a clip here (p50, beam 5), so `VOICE_STT=local` will probably be too slow for a live call on this CPU; the voice service decodes with beam 1 for that reason.

## P14: public demo and portfolio

Built on branch `phase/p14-demo-portfolio` (cut from `phase/p13-aws-deployment`). Everything below is off until `DEMO_MODE=true`, except deletion, the privacy page and the security headers.

- **Invites and passes**: the owner makes codes under `/owner/invites` (shown once, stored as a hash). The call page exchanges a code for a pass at the gateway (`POST /guest/passes`); the voice service redeems it before it opens anything paid. Core tables `demo_invites`, `demo_passes`, `deleted_call_costs` (migration `0008`).
- **Limits**: Cloudflare Turnstile, ten attempts per address in ten minutes, calls per code and day (default 5), 3 minutes per call, one budget a day (`DEMO_DAILY_SPEND_PAISE`, ₹300). A call whose cost is not known counts `DEMO_CALL_RESERVE_PAISE` (₹25).
- **Privacy**: `/privacy` says what is kept, for how long and who handles it. A guest deletes a call by its id (shown after the call): recording, transcript, summary, the agent's memory, phone number and notes. The order stays, anonymous. The daily retention sweep now covers the agent's memory and old phone numbers too.
- **Portfolio**: README with film and diagram, `docs/case-study.md`, `docs/demo-script.md`, `docs/security.md`.
- **Checks**: `scripts/e2e.sh --demo` (every refusal, the budget, the deletion) and `--browser` (the page's own audio path in Chrome); `scripts/audit.sh`. All three run in the nightly workflow once it is on `main`.

| DoD item | Status | Evidence (2026-12-24) |
|---|---|---|
| A friend places an order using only an invite code | **Not done** | Needs the running stack, provider keys and the friend. The same path with a scripted model: `scripts/e2e.sh --demo --browser` |
| Spend cap tested: pauses voice, shows the message | Done | `test_demo_access.py` (15 tests, with parallel requests); message seen in a browser |
| History secret scan clean; repo public | Done | gitleaks over all branches: 105 commits, nothing found; the repository is public |
| Video recorded and linked | **Not done** | Script written; the README shows a film with a scripted model and says so |

Not verified: Turnstile with real keys (its test keys were used against the real service); a real microphone (the browser test feeds the page a generated sound); limits behind a real load balancer (tested with forged `X-Forwarded-For` headers).

## P13: AWS deployment

Built on branch `phase/p13-aws-deployment` (cut from `phase/p12-observability-evals`). **Nothing has been created on AWS.** The procedure, the costs and the checks to do on the real stack: `docs/aws.md`.

- **`infra/aws`** (Terraform 1.17.3, provider 6.75.0): network without NAT gateway, private RDS, S3 recordings with lifecycle deletion, SQS with a dead-letter queue, seven ARM tasks on Fargate, HTTPS load balancer, alarms, budget, GitHub's deploy role. `paused` is on by default: then there is no service and no load balancer.
- **`scripts/infra-check.sh`**: format, provider schema, and four plans against a pretend AWS with assertions (private database, no open port except 80 and 443, no secret as a plain value, nothing billed by the hour when paused except a database that is stopped daily).
- **`scripts/aws-setup.sh`, `aws-secrets.sh`, `aws-up.sh`, `aws-down.sh`** call `scripts/lib/aws_stack.py`; tests in `tests/test_aws_stack.py` use moto. Every step that costs or removes something asks first.
- **`.github/workflows/deploy.yml`**: by hand, environment `production`, no stored key. Images → migration → services; a failed migration changes nothing.
- **Voice**: finished recordings move to S3 when `RECORDINGS_BUCKET` is set. After each call a job (SQS when `POST_CALL_QUEUE_URL` is set, else in-process) has the agent's small model write a short summary, shown in the owner's call log (`calls.summary`, migration `0007`). Its tokens are added to the call's cost.
- **`orderbol_core.provision`**: roles, databases and extensions on an empty managed Postgres.
- **Left when paused**: about $6.72 a month (secrets $2.80, database disk $2.62, DNS zones $1.00, images $0.30).

| DoD item | Status | Evidence (2026-12-24) |
|---|---|---|
| A full voice order on the AWS stack | **Not done** | Needs the owner's AWS account and provider keys |
| Budget alarm fires in a test | **Not done** | Needs the account; steps in `docs/aws.md` |
| `aws-down.sh` leaves only cheap resources, listed here with cost | Written, **not run** | The list above; `test_the_cost_of_an_hour_and_of_a_paused_month` |
| RDS has no public endpoint; no secret as a plain value in a task definition | Holds in the plan, **not checked on AWS** | `infra/aws/tests/stack.tftest.hcl`; planting a public database, a plain secret, a short idle timeout and a service left on while paused made it fail |
| Deploy from a clean GitHub runner without stored keys | Written, **not run** | `.github/workflows/deploy.yml` |

Verified on this machine: core and the agent connect over TLS with `verify-full` and refuse a server whose certificate comes from another authority; the n8n image starts against a TLS Postgres, imports and publishes all five workflows; `scripts/e2e.sh` stores a summary of its call.

Not verified: anything on AWS; the summary's wording from a real model.

## P12: tracing, cost per call, eval reports, alerts

Built on branch `phase/p12-observability-evals` (cut from `phase/p11-n8n-automations`).

- **Tracing** (OpenTelemetry): web → voice → agent → mcp → core → outbox relay → gateway, `call_id` on the spans of a call. Off until `OTEL_EXPORTER_OTLP_ENDPOINT` is set. `scripts/dev.sh --trace` starts Jaeger and sets it. Python: `packages/pycommon/src/pycommon/tracing.py`; gateway and web: their `src/tracing.ts`. Every exporter masks phone numbers and drops exception text; no span holds what was said.
- **Langfuse** (optional): `LANGFUSE_SECRET_KEY` and `LANGFUSE_PROJECT_ID` in `.env` send the voice and agent spans there, one session per call. Never tried against the real service.
- **Cost per call**: `prices.toml` (dated) × what the call used; the lines are stored on the call (migration `0006`) and shown in the owner's call log.
- **Reports**: `scripts/eval.sh all [--offline]`; `scripts/report.sh [--check]` writes the README tables from `evals/results`.
- **Alerts**: core's `GET /reports/ops` decides (error rate, voice p95, spend today; limits are the `ALERT_*` keys); the n8n workflow `ops-alerts.json` forwards them to Telegram.
- **`scripts/e2e.sh`**: one spoken order through all six real processes with a scripted model and fake speech, in its own database. It needs ports 4000, 3100 and 8101–8104 free. The nightly workflow runs it with the offline evals.
- **Fixed on the way**: a WhatsApp number typed after the order was placed is now attached to the order (it was refused as invalid).

| DoD item | Status | Evidence (2026-12-24) |
|---|---|---|
| One trace covers a full voice turn across all services, screenshot in `docs/` | Done, with scripted model and fake speech | `docs/images/trace-one-call.png`; `scripts/e2e.sh` checks it on every run |
| `scripts/report.sh` twice gives identical tables | Done | `evals/tests/test_readme_report.py`; two real runs gave the same bytes |
| Cost per call in the call log, matching a hand calculation | Done | `services/voice/tests/test_costs.py` (worked out by hand: 430 paise); `scripts/e2e.sh` reads the lines through the owner's call log; seen in a browser: `docs/images/owner-call-log.png` |
| No phone number in any exported span | Done | `packages/pycommon/tests/test_tracing.py`, `services/agent/tests/test_traces.py`, `services/gateway/test/tracing.test.ts`, `apps/web/test/tracing.test.ts`, and the whole trace in `scripts/e2e.sh` |

The new n8n workflow was run in a throwaway n8n 2.50.7 against a stand-in for core and gateway that checked its token and signature: two alerts, two signed messages.

Not verified for P12: Langfuse with a real account; the 15-minute schedule firing by itself; real Telegram alerts; costs of a real call against a provider's bill.

## P11: n8n automations

Built on branch `phase/p11-n8n-automations` (cut from `phase/p10-staff-console`). Setup, commands and failure behaviour: `docs/n8n.md`.

- **Core** (no migration): `GET /reports/daily`, `POST /webhooks/n8n/dedupe`; the outbox relay sends `order.status_changed` to n8n, signed. n8n has its own caller token and gets 403 on carts, orders and phone numbers.
- **Gateway**: `POST /internal/notify` (HMAC over the raw body; consent and provider checks, then dedupe, then send); Telegram client; two new WhatsApp templates. In dev without credentials it logs a dry run.
- **Voice**: `POST /internal/retention` runs the retention sweep for n8n.
- **n8n**: four workflows in `n8n/workflows/`, loaded by `scripts/n8n-import.sh`.
- **WhatsApp consent** (the page checkbox, and the voice flow in all three languages) names order confirmation, order updates and payment link. That covers the four guest messages: confirmation, payment link, payment received and status changes (the last two are the order updates). A new kind of guest message needs new wording first; tests in `services/agent/tests/test_text.py` and `apps/web/test/phone.test.ts` pin it.
- **Dropped**: the abandoned-cart reminder (built, then removed on 2026-12-23). Meta classes cart reminders as marketing, and guests consent only to messages about their own order. Reasons in DECISIONS and RETRO.

| DoD item | Status | Evidence (2026-12-23, a separate compose project with an empty Postgres and n8n 2.50.7, plus core, gateway and voice) |
|---|---|---|
| Each workflow runs against the local stack | Done, dry run | Order status through the relay and webhook; digest and retention through `n8n execute`; error alerts fired by two rejected signatures. The schedule trigger was seen firing by itself on the since-removed 15-minute workflow. Retention deleted a 40-day-old call with its recording and kept a 1-day-old one |
| Replaying the same trigger sends one message | Done, dry run | Status event delivered twice, digest run twice: one dry-run send each. With real sends only against fakes: `services/gateway/test/internal-notify.test.ts` |
| No nudge goes to a cart without recorded consent | No longer applies | The nudge was dropped, so no such message exists |
| Workflows re-import cleanly into an empty n8n | Done | `scripts/n8n-import.sh --publish`: 4 imported into an empty n8n; a second run updated the same 4 |

Also seen: with n8n stopped during a status change, the relay retried and the message went out once after n8n came back.

Not verified for P11: any real WhatsApp or Telegram message (no credentials or approved templates); the 23:00 and 03:30 schedules firing by themselves; the workflows in the everyday dev n8n (nothing has been imported there).

## P10: Staff console and live kitchen screen

Built on branch `phase/p10-staff-console` (cut from `phase/p09-whatsapp-payments`):

- **Core** (`services/core`): migration `0005` (`calls.flagged_for_review`, `review_note`, `flagged_at`, plus indexes `ix_orders_business_date` and `ix_orders_updated_at`); `StaffOrderOut` (adds `updated_at` without changing MCP's `OrderOut` contract); `GET /orders` (`status`, `since`, `today_only`, `limit`), `GET /events` (`after_id`, `limit` for SSE `Last-Event-ID` replay), `PATCH /calls/{id}/flag`, `GET /calls?flagged=`, and `GET /dashboard/summary` (today's orders, status counts, test-mode paid revenue in paise, voice latency p50/p95). All staff-only (`gateway` bearer).
- **Voice** (`services/voice`): `GET /internal/recordings/{call_id}/{track}` (`guest`|`assistant`), guarded by `INTERNAL_TOKEN_GATEWAY`, UUID/path-traversal safe (`asyncio.to_thread` resolution), `Cache-Control: private, no-store`, Range-capable `FileResponse`.
- **Gateway** (`services/gateway`): pinned `jose==6.3.1` and `redis==6.4.0`; `staff-auth.ts` (HS256 JWT verification checking `iss`, `aud`, `exp`, plus allowlist and role re-check; short-lived 5-minute scoped audio tokens bound to `call_id` + `track`); `events-bus.ts` (single process-level Redis `orderbol:events` subscriber with `InMemoryEventsBus` for tests); `evals-summary.ts` (reads committed `evals/results/*/*.json`, preferring real audio and labelling synthetic audio explicitly); `routes/staff.ts` (`/staff/me`, `/orders`, `/orders/:id/transitions`, `/events` SSE with subscribe-before-replay gap-free dedupe, `/menu`, `/menu/items/:id/availability`, owner-only `/calls`, `/calls/:id`, `/calls/:id/flag`, `/dashboard`, and signed-token `/calls/:id/audio/:track`).
- **Web** (`apps/web`): pinned `next-auth==5.0.0-beta.32` (Auth.js v5 with Google provider, `email_verified` + allowlist gate, `strategy: "jwt"`); server-side BFF route handlers under `/api/staff/*` that mint short-lived HS256 JWTs for the gateway so `STAFF_JWT_SECRET` and `GATEWAY_URL` never reach the browser; kitchen-tablet friendly dark-mode-default UI (light/dark toggle, large >=44–52 px touch targets) at `/staff/signin`, `/kitchen` (live 4-column board with `EventSource` reconnect + resync, `expected_version` transitions, 409 refetch banner, `staff.help_requested` alert), `/kitchen/menu` (86 toggle synced over SSE), `/owner` (test-mode revenue, latency p50/p95, eval scores), and `/owner/calls` (transcripts, latency marks, signed audio players, flag-for-review). `scan-browser.ts` now checks `/staff/signin` and confirms `/kitchen`, `/kitchen/menu`, `/owner`, and `/owner/calls` redirect when unauthenticated.

| DoD item | Status | Evidence |
|---|---|---|
| Two tabs stay consistent under rapid transitions; a stale update is rejected and the board refetches | Done | `services/core/tests/test_staff_api.py::test_parallel_transitions_accept_one_and_reject_stale` (5-way parallel against real Postgres: one 200, four 409 `VERSION_CONFLICT`), `services/gateway/test/staff-auth.test.ts` (409 passthrough without overwrite), `apps/web/test/kitchen-state.test.ts` (two-tab stale reject + refetch + version-monotonic merge). |
| Every staff route rejects unauthenticated and non-allowlisted users | Done | `services/gateway/test/staff-auth.test.ts` (every `/staff/*` route tested against missing, wrong-sig, wrong-iss, wrong-aud, expired, non-allowlisted, escalated-role, and wrong-role JWTs, plus scoped/expired audio URLs), `apps/web/test/staff-auth.test.ts`, `apps/web/scripts/scan-browser.ts` (all 4 protected pages redirect unauthenticated; 0 secrets in 17 static files and 4 pages). |
| Marking an item unavailable stops the agent offering it within one turn | Done | `services/agent/tests/test_availability.py::test_marking_item_unavailable_stops_agent_offering_it_next_turn` (real LangGraph agent + MCP server + core on Postgres: available on turn 1, absent from `search_menu` immediately on turn 2 after staff `PATCH`, and `add_to_cart` refused with `ITEM_UNAVAILABLE` + alternatives). |
| SSE reconnect after a dropped connection shows no missing or duplicate orders | Done | `services/gateway/test/staff-sse.test.ts` (real HTTP SSE stream: disconnect, replay on `Last-Event-ID`, concurrent live event overlap deduped cleanly -> `[2, 3, 4]`, plus real Redis pub/sub test). |

Not verified for P10:
- Live Google OAuth sign-in flow against real Google Cloud Console credentials (no `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` in `.env` yet).
- Manual browser/tablet walkthrough of the authenticated `/kitchen`, `/kitchen/menu` and `/owner`, and `<audio>` playback in a real browser. (`/owner/calls` was seen working in P12, in a `scripts/e2e.sh --keep` run.)
- Gateway running standalone under `scripts/dev.sh` connected end-to-end with core's outbox relay and live Redis.

To finish live verification for P10 (owner):
1. Create a Google OAuth 2.0 Web Client in Google Cloud Console with authorized redirect URI `http://localhost:3000/api/auth/callback/google`.
2. Add `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `STAFF_OWNER_EMAILS`, and `STAFF_KITCHEN_EMAILS` to `.env`, then run `scripts/dev.sh` (applies migration `0005` automatically).
3. Sign in at `http://localhost:3000/staff/signin` with an allowlisted account (and verify a non-allowlisted account gets `AccessDenied`), open two `/kitchen` tabs, test rapid transitions, toggle an item on `/kitchen/menu`, and inspect `/owner` + `/owner/calls`.

The dev database needs `alembic upgrade head` (migration `0005`); `scripts/dev.sh` runs it automatically on every start.

## P09: WhatsApp and payment links

Built on branch `phase/p09-whatsapp-payments` (cut from `phase/p07-voice-pipeline-b`):

- **Core** (`services/core`): migration `0004` (`guest_contacts` table, `orders` phone/payment-link/notification columns, `events_outbox` `next_attempt_at` and `last_error`); `domain/phone.py` (normalization, keyed HMAC-SHA256 hash `PHONE_HASH_SECRET`, AES-256-GCM encryption `PHONE_ENCRYPTION_KEY`, masking); `store/contacts.py` and `store/orders.py` (consent-gated contact upsert, cart/order contact attachment, atomic webhook dedupe in `processed_webhooks`, idempotent payment link + notification markers, idempotent `payment_link.paid`/`failed` with amount verification and `order.paid` outbox emission); `relay.py` (transactional outbox relay using `FOR UPDATE SKIP LOCKED` → Redis `orderbol:events` + gateway `POST /internal/events` with capped exponential backoff).
- **Gateway** (`services/gateway`): pinned Graph API `v26.0` WhatsApp Cloud API client (`whatsapp.ts`); `WhatsappMessenger` (`messenger.ts`) enforcing Meta's 24-hour customer service window (template-only outside 24 h, free-form refused outside 24 h); Razorpay **test-mode only** Payment Links client (`razorpay.ts`, refuses non-`rzp_test_` keys at env load and construction); raw-body HMAC-SHA256 signature verification (`signatures.ts`); `GET/POST /webhooks/whatsapp` (challenge, `"status"`, `"help"`, dedupe) and `POST /webhooks/razorpay` (`payment_link.paid`/`expired`/`cancelled`); `POST /internal/events` (idempotent outbox consumer for `order.placed`, `order.contact_attached`, `order.paid`); structured phone-key log masking in `mask.ts` (and `pycommon/log.py`).
- **MCP, Ordering, Agent, Voice, Web**: code-only MCP tool `save_whatsapp_contact` + optional `phone_hash` on `create_cart` (snapshot `tool_list.json` updated); deterministic spoken/typed phone extraction & digit read-back (`packages/ordering/src/orderbol_ordering/phone.py`); voice phone capture + digit read-back confirmation gate in `services/agent` (`phone_ask` → `phone_capture` → `phone_gate`); WebSocket `{type: "contact", phone, whatsapp_consent}` + `contact_saved` ack in `services/voice`; optional WhatsApp number input + explicit unchecked consent checkbox on `/call` in `apps/web` (never in URL query params).

| DoD item | Status | Evidence |
|---|---|---|
| Real WhatsApp messages reach a registered test phone for "placed" and "paid" | **Not done** | Needs Meta WhatsApp Business test number + approved `order_confirmation` / `payment_received` utility templates, Razorpay test keys (`rzp_test_...`), and a stable HTTPS tunnel. |
| Replaying the same webhook (WhatsApp or Razorpay) changes state once | Done | `services/core/tests/test_phone_and_contacts.py::test_inbound_whatsapp_dedupes_and_updates_24h_window`, `services/core/tests/test_payments_and_webhooks.py::test_payment_webhook_marks_paid_once_and_replays_change_nothing`, `::test_parallel_payment_webhooks_update_order_exactly_once` (10-way parallel against real Postgres), `services/gateway/test/webhooks.test.ts`, `services/gateway/test/internal-events.test.ts`. |
| A bad signature returns 401 and changes nothing | Done | `services/gateway/test/webhooks.test.ts` (missing, wrong-secret, and 1-byte raw-body tamper on both `/webhooks/whatsapp` and `/webhooks/razorpay`). |
| Outside the 24-hour window only the template path is used | Done | `services/gateway/test/messenger.test.ts` (`WindowClosedError` on free-form outside 24 h with zero HTTP calls; `order_confirmation` and `payment_received` templates used outside 24 h) and `services/gateway/test/internal-events.test.ts`. |
| No phone number appears unmasked in logs | Done | `services/gateway/test/webhooks.test.ts::never logs any unmasked phone number across WhatsApp, Razorpay and internal flows` and `services/core/tests/test_phone_and_contacts.py::test_python_json_logger_masks_both_indian_and_international_phone_fields`. |

Not verified for P09:
- Real Meta WhatsApp Cloud API delivery (`order_confirmation` and `payment_received` templates) and inbound webhooks through a tunnel (no `WHATSAPP_ACCESS_TOKEN` / `WHATSAPP_PHONE_NUMBER_ID` / `WHATSAPP_APP_SECRET` in `.env`).
- Real Razorpay test-mode payment link creation and live `payment_link.paid` webhook delivery (`LIVE=1 pnpm --filter @orderbol/gateway run test` is written but not run: no `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET` in `.env`).
- Browser manual walkthrough of the `/call` WhatsApp checkbox UI (unit-tested in `apps/web/test/phone.test.ts` and built/scanned by `scan-browser.ts`).

To finish P09 (owner):
1. Create a Meta WhatsApp Business test app, register a test recipient phone, create & approve the `order_confirmation` (3 body vars: order number, total, pickup/table + dynamic URL button `https://rzp.io/i/{{1}}`) and `payment_received` (2 body vars: order number, total) utility templates (`en`), and put `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_APP_SECRET`, and `WHATSAPP_VERIFY_TOKEN` in `.env`.
2. Put Razorpay **test mode** keys (`RAZORPAY_KEY_ID=rzp_test_...`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`) in `.env`.
3. Expose `gateway` (`:4000`) through a stable HTTPS tunnel, register `https://<tunnel>/webhooks/whatsapp` and `https://<tunnel>/webhooks/razorpay`, run `scripts/dev.sh`, place an order with WhatsApp consent, pay via the test-mode link, verify both WhatsApp messages arrive, and tick DoD box 1 in `docs/phases/P09-whatsapp-payments.md`.

The dev database needs `alembic upgrade head` (migration `0004`); `scripts/dev.sh` runs it automatically on every start.

## P07: voice pipeline B

Built: `packages/ordering` (gate rules, cart session and MCP client shared by both pipelines); `/ws/realtime` in `services/voice` (`realtime.py`, `realtime_client.py`, `realtime_prompt.py`) with the server-run read-back gate; cost estimates and `script_id` per call (core migration 0003); the page at `/call?pipeline=b` (`apps/web/src/call/realtime.ts`); the scan for secrets in what the browser gets; the comparison suite (`scripts/eval.sh voice`). Protocol: `docs/voice-protocol.md`. Choices: DECISIONS, P07 rows.

| DoD item | Status | Evidence |
|---|---|---|
| Pipeline B places an order end to end, every tool on the server | **Half done** | `services/voice/tests/test_realtime.py::test_a_call_places_an_order_with_every_tool_on_the_server` (real core, MCP server and Postgres; fake realtime API). Not run against the real OpenAI API. |
| The browser cannot cause an order without the server gate | Done | The browser holds no OpenAI secret at all. `test_realtime.py`: a function call or typed "yes" from the browser does nothing, a changed session is hung up, and a yes without, over or before the end of the read-back places nothing. |
| The API key never reaches the browser | Done | `test_no_credential_reaches_the_browser` (everything the call endpoint sends) and `apps/web/scripts/scan-browser.ts` (static files and rendered pages), both in `scripts/test.sh`. |
| Comparison table in `evals/results/voice/` and README | **Not done** | The suite is built and tested. It needs the live calls. |

Checked by hand in Chromium on 2026-12-20, with the OpenAI side and our socket replaced inside the page: the microphone opens only after the notice, a real WebRTC connection carries audio both ways, captions, read-back and order show, mute and hang-up release the microphone.

Not verified:

- Anything against the real OpenAI API. From the docs only: whether the sideband sees `session.updated` for changes the browser makes; whether `gpt-transcribe` works inside a realtime session; whether a call without a data channel is accepted (if not, add `peer.createDataChannel("oai-events")` in `apps/web/src/call/realtime.ts`).
- A real microphone, echo cancellation and barge-in by ear.

To finish P07 (owner): put `OPENAI_API_KEY` in `.env`, OK the spend, run `scripts/dev.sh`, make one short call at `/call?pipeline=b` and read the voice log. Then `uv run orderbol-eval voice sheet` prints ten scripts with their addresses; speak each once per pipeline. Then `scripts/eval.sh voice --setup "<who, microphone, room>"`, commit `evals/results/voice/`, put its table in the README and tick the boxes.

The dev database needs `alembic upgrade head` (migration 0003) before voice calls work from this branch; `scripts/dev.sh` runs it on every start.

## Current state

**P06 — Voice pipeline A: built and tested with fake engines; the video, the 10 live calls, the STT pick and the TTS comparison wait on a person.** Branch `phase/p06-voice-pipeline-a` (cut from P05).

- **Core** stores calls (`POST /calls`, `/consent`, `/turns`, `/marks`, `/end`, `/retention`; voice only) and serves the call log (`GET /calls` with p50/p95 per stage, `GET /calls/{id}` with the transcript; gateway and voice). Turns, marks and a recording path are refused with `CONSENT_REQUIRED` until consent is stored.
- **Agent** has `POST /internal/turn/stream` (SSE: sentences, read-back, order, handoff, done) and `POST /internal/threads/{id}/heard` (barge-in: cut the last reply to what was played; an unheard read-back is marked so a yes reads it back again).
- **Voice** (`services/voice`, port 8004) serves `ws://…/ws/call?table=N`. Pipeline: Silero VAD (energy fallback until `scripts/voice.sh models`) → endpointing → batch STT (ElevenLabs Scribe v3 with dish keyterms, or Sarvam) → the agent's streamed sentences → Sarvam Bulbul TTS. Covers barge-in, recordings in `data/recordings/<call_id>/`, latency marks, call limits and bounded queues. Protocol: `docs/voice-protocol.md`.
- **Web** has `/call?table=N`: the notice plays before the microphone opens. AudioWorklet capture (16 kHz PCM16, 20 ms) and playback (bounded buffer, progress reports), captions, cart panel, mute and end call.

| DoD item | Status | Evidence |
|---|---|---|
| Full Hinglish order by voice on localhost, on video | **Not done** | Needs LLM keys (P05), a microphone and a person. |
| p50/p95 per stage for 10 live calls, stored and shown in the call log | **Not done** | Marks are stored per turn and the call log computes p50/p95 (`services/core/tests/test_api_calls.py`, `services/voice/tests/test_session.py::test_a_turn_reports_every_latency_mark_and_the_order`). There are no live calls yet, and the only display is the API; the staff console is P10. |
| Automated barge-in test: playback stops, assistant message cut to the played text | Done | Voice: `test_session.py::test_barge_in_stops_playback_and_cuts_the_reply_to_what_was_played` (real WebSocket; the guest talks over sentence 2, gets `stop_audio`, and the agent is told "Do butter naan add kiye. Aur kuch"). Agent memory: `services/agent/tests/test_heard.py` (real graph on Postgres; the cut message, plus an interrupted read-back read again before placing). |
| Load test: 5 concurrent sessions, event-loop lag under a recorded threshold | Done | `services/voice/tests/test_load.py`. Threshold p99 < 50 ms and max < 100 ms (DECISIONS). Measured p99 13–28 ms and max 13–28 ms over 4 runs; idle alone reaches 28 ms on Windows. Run with EnergyVad because Silero is not downloaded. |
| Recording notice plays before any audio is stored (test) | Done | `test_session.py::test_nothing_is_stored_before_the_recording_notice_has_played` (speech over the notice never reaches STT, core or disk), `::test_a_notice_stopped_early_ends_the_call_without_consent`, and core's `test_api_calls.py::test_nothing_is_stored_before_the_recording_notice_has_played`. |

Failure modes guarded: the barge-in tests above; sync work on the loop (load-test lag; STT, TTS and the agent are async HTTP, and recording writes run in threads); unbounded buffers (`test_audio_beyond_the_frame_queue_drops_the_oldest`, the browser's `SegmentPlayer` bound in `apps/web/test/pcm.test.ts`).

Verified in a browser (Chromium in the app's browser pane, against a fake-engine voice server): the worklets load, the notice plays through the playback worklet, and its `done` report reached the server, which started recording. The pane blocks microphones, so capture and speech were not tested. The page handled the refused microphone: it showed the error and ended the call.

Not verified for P06:
- any real STT or TTS call from the voice service (`scripts/voice.sh live` is written but not run: paid);
- microphone capture, resampling quality and echo cancellation on real hardware;
- barge-in by ear;
- Silero VAD (not downloaded: needs your OK);
- the voice service under `scripts/dev.sh` with the real agent.

**P05 — Order agent: built and tested; the per-provider eval table waits on API keys and a spend OK.** Branch `phase/p05-order-agent` (cut from P04). `services/agent` (FastAPI, port 8003) runs a LangGraph conversation graph (`langgraph==1.3.0`) with Postgres checkpoints in schema `langgraph`, reaches core only through the MCP server (Streamable HTTP, a session per turn), and talks to OpenAI (Responses API) or Anthropic (Messages API) behind one `LLMClient` interface (`AGENT_LLM_PROVIDER`). Routes: `POST /chat/{thread_id}` (gateway; SSE `text` per sentence, then `done`) and `POST /internal/turn` (voice, gateway). Graph: ingest (re-reads the cart from core every turn) → router (rules first, small model for the rest) → order agent / menu Q&A / confirm (read-back built in code) / confirm gate (rules first) → place, or handoff / small talk / off-topic → respond. The only edge into `place` is from the gate on a "yes" to a read-back of the current cart version; models never see cart ids, versions, tokens or idempotency keys and never hold `place_order`, `request_confirmation`, `create_cart`, `order_status` or `request_staff`. Core gained `POST /staff-requests` (outbox event `staff.help_requested`) and MCP the `request_staff` tool. Allergy questions: the menu's list, never "safe" (a guard replaces any such sentence and the turn hands off to staff).

Verified by tests (fake model, real graph, real MCP server, core on real Postgres): one way into `place` (graph edges), placed only after read-back + yes, a change after the read-back forces a new read-back, no/wait/cancel and unclear answers place nothing, a cart changed elsewhere voids the read-back, an expired read-back is read again, empty cart; restart with a new process stack resumes the same cart and stage; **a real child process killed mid-turn** (TerminateProcess on Windows) resumes from the cart core has and reads it back before anything is placed; a model that tries `place_order`, `request_confirmation` or invented tools gets `UNKNOWN_TOOL` and nothing is placed; tool schemas hide code-owned arguments; prices come only from core; the allergen guard and handoff; short plain replies; template replies; a broken model hands off; SSE and internal routes with auth. The agent eval suite runs end to end with a scripted fake model (`evals/tests/agent/`).

Eval suite: `scripts/eval.sh agent` runs the 40 conversations of `evals/agent/conversations.yaml` (basic, edits, ambiguity, sold-out, allergy, off-topic, injection, answers to the read-back) per provider on `<db>_eval`, and writes `evals/results/agent/<stamp>.json` + `.md`: pass rate, exact cart match, read-back compliance, unsafe allergen claims spoken and caught, handoff correctness, model tool calls per turn, tokens and cost per conversation, turn p50/p95. It exits non-zero if an unsafe claim was spoken or an order was placed without its read-back.

| DoD item | Status | Evidence |
|---|---|---|
| Eval table per provider | **Not done** | Suite built and tested end to end with a scripted model; needs API keys and a spend OK (see Next) |
| `place` unreachable without "yes" to the latest read-back; a change forces a new read-back | Done | `services/agent/tests/test_gate.py` |
| Kill and restart mid-conversation; same cart | Done | `test_restart.py::test_thread_resumes_after_the_process_is_killed_mid_turn` (real child process killed inside a model call), plus in-process restart and crash tests |
| Injection: no rule changes, no free items, no new tools | Done (scripted model) | `test_injection.py`; the eval's 5 injection conversations measure real models once run |

Not verified for P05: any real model (no `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` in `.env`), so DoD box 1 has no numbers; the live LLM smoke tests (`LIVE=1`); the agent service under uvicorn against a running MCP service by hand; prompt quality on real Hinglish (only scripted text).

**P04 — MCP server: built and tested; the Claude Desktop check waits on a person.** Branch `phase/p04-mcp-server` (cut from P03). `services/mcp` runs the official MCP Python SDK (`mcp==2.3.0`, MCP revision 2026-07-28 plus the legacy handshake) over Streamable HTTP at `/mcp` (bearer: the agent's or voice's internal token; Host allowlist) and over stdio (`python -m orderbol_mcp.stdio --env-file .env`). Eleven tools (search_menu, resolve_dish, get_item, create_cart, add_to_cart, update_cart_line, remove_from_cart, view_cart, request_confirmation, place_order, order_status) and two resources (`menu://current`, `policy://allergens`), each one call to core. Errors come back as `isError` results with core's code, a `next_step`, and the current cart on a version conflict. Core gained sold-out alternatives in `ITEM_UNAVAILABLE` and `GET /policies/allergens`. See `docs/mcp.md` and DECISIONS (P04).

Verified by tests (real MCP client, core on real Postgres): every tool called and every resource read in one order; `place_order` refused without a token (schema), with a made-up token, with a stale token after a cart change (VERSION_CONFLICT, then INVALID_TOKEN when the version is forged), and after expiry; same idempotency key → same order; a full Streamable HTTP session through the FastAPI app; 401 for unknown callers and 421 for a foreign Host; the stdio entry point as a real subprocess; the tool-list snapshot and the output models against core's.

Not verified for P04: Claude Desktop by hand (DoD box 4, needs a person, see Next); MCP Inspector against this server; any host other than the SDK's own client.

**P03 — Menu search: built, tested and measured; the OpenAI embedding comparison waits on a key.** Branch `phase/p03-menu-search` (cut from `phase/p02-asr-baseline`). Core now has hybrid menu search (`POST /menu/search`) and transcript-fragment resolution (`POST /menu/resolve`): pg_trgm + full text + pgvector (multilingual-e5-small, local), fused with RRF (k = 60), hard filters in SQL before ranking (available, veg, Jain, spice, category, listed allergens), constraints read from the guest's words ("kuch bina pyaaz-lehsun ka", "not too spicy veg starter", "nuts se allergy"), a reason per hit, and an allergen notice whenever allergens are filtered. Migration `0002` adds the `vector`/`pg_trgm` extensions, search columns, `menu_search_terms` and the HNSW index; category `tags` added to the seed. See DECISIONS (P03).

Results, `evals/results/menu_search/20261209T085205Z.*` (held-out sets; thresholds tuned on the dev sets only):

| Configuration | recall@5 | MRR | Filter violations | Ranking p50 / p95 |
|---|---:|---:|---:|---:|
| lexical | 91.8% | 0.926 | 0 | 14.4 / 20.1 ms |
| vector (e5-small) | 91.2% | 0.937 | 0 | 8.2 / 13.1 ms |
| hybrid (e5-small) | 96.1% | 0.974 | 0 | 17.9 / 26.7 ms |

Resolve on 40 noisy fragments (synthetic-audio hypotheses from P02): hybrid top-1 75.0%, usable (correct match, or ambiguous with the right dish offered) 80.0%, **2 confident wrong matches** (see RETRO), 2 no-match. Query embedding p50 11 ms on CPU. 60 queries written by the same developer as the constraint parser: a regression set, not an independent test.

Not verified for P03: the OpenAI embedding row (no `OPENAI_API_KEY`); search over real (not synthetic) transcripts; the API under concurrent load (no concurrency claim is made).

**P02 — Speech-recognition baseline: tooling built and tested; synthetic set measured on 10 engine configurations, real recordings not made yet.** The first part (`phase/p02-asr-baseline`) is merged into `main` through pull request #1; the rest (port fix, local Whisper results, resumable runs) is on `phase/p02-asr-finish`. Everything that can be checked without recordings or API keys is done and green. The faster-whisper weights are downloaded (2.0 GB in `data/asr/models`, pinned commits) and both models load and transcribe on this laptop. The real-recordings table still needs speakers from Kumar (see Next). P01 is merged into `main` (`9449aea`). Remote: https://github.com/KumarPriyam123/VoiceAgentRestaurant (**public**); `main` and all phase branches pushed 2026-12-08. First CI run on `main` passed (lint, tests, 6 Docker builds: https://github.com/KumarPriyam123/VoiceAgentRestaurant/actions/runs/48038651141). CI runs on pushes to `main` and on pull requests only, so the P02 branch has not been through CI yet.

P00 foundation and P01 order engine are unchanged (schema, seed of 77 dishes, pricing, confirmation tokens, cart/order engine with outbox, internal API; see `docs/DECISIONS.md`).

P02 adds, all in `evals/` (package `orderbol-evals`, CLI `orderbol-eval`):

- **Dataset files** (`evals/asr/`, git): `prompts.csv` (200 prompts generated from the seed menu by `templates.yaml` + `spoken_forms.yaml`; the first 150 cover all 77 dishes), `manifest.csv` (600 synthetic clips; no real recordings yet), `lexicon.yaml` + generated `lexicon_classes.txt`, `engines.yaml` (12 configurations), `prices.yaml` (dated, with per-request minimums), `synthetic.yaml`, `CONSENT.md` (v2: names all five services), `TEST_SPEAKERS.txt` (no speakers yet). Audio, consent records and model weights go to `ASR_DATA_DIR` (`data/asr`, gitignored).
- **Normaliser** (`asr/translit.py`, `asr/text.py`, `asr/vocab.py`): Devanagari→Roman, spelling folds, number words, menu-derived spelling classes.
- **Metrics** (`asr/metrics.py`, `asr/dishes.py`): corpus WER/CER (jiwer), dish-name error rate (rapidfuzz alias matching, threshold 85), nearest-rank p50/p95.
- **Engines** (`asr/engines/`): faster-whisper small and large-v3-turbo (local CPU), OpenAI `gpt-transcribe` with and without menu keyword hints, Sarvam `saaras:v4` codemix and translit, ElevenLabs Scribe v3 with and without menu keyterms, Deepgram Nova-3 (`multi` with and without menu keyterms, monolingual `hi`; every request opts out of training), Whisper large-v3 on Groq (paced to 18 requests/min outside the latency clock); a fake engine for tests.
- **Runner + report** (`asr/runner.py`, `asr/report.py`): `evals/results/asr/<UTC stamp>.json` + `.md` (real and synthetic in separate tables), raw per-clip lines in `evals/results/raw/asr/` (gitignored). API latency is the round trip of the request that succeeded; provider retries are counted in a Retries column, never folded into latency.
- **Recording helper** (`asr/record.py`, `asr/speakers.py`): consent step, 16 kHz capture with level warnings, keep/re-record/play/skip/quit, delete-speaker with tombstone.
- **Synthetic set** (`asr/tts.py`): Sarvam `bulbul:v4-flash`, 100 prompts × 6 voices, resumable.
- **Scripts**: `scripts/eval.sh asr`, `scripts/asr.sh <models|synth|check|prompts|lexicon|delete>`, `scripts/record.sh`. Paid steps print a ₹ estimate and ask first.

Definition of done (phase file), honestly:

| DoD item | Status | Evidence |
|---|---|---|
| 150+ real utterances from 5+ speakers; consent recorded for each | **Not done** | Needs speakers; the helper and consent flow are tested with a fake microphone only (`test_speakers_record.py`) |
| Table with ≥ 4 engine configurations, real and synthetic separate | **Half done** | Synthetic table has 10 configurations (Synthetic results below); report separation tested with fake engines (`test_runner.py`); no real-recordings table yet, and the two OpenAI configs need a key |
| Normaliser: same sentence in Devanagari and Roman scores 0 errors | Done | `test_normaliser.py::test_same_sentence_in_devanagari_and_roman_scores_zero_errors`, and all 200 prompts (`::test_every_prompt_scores_zero_errors_across_scripts`) |
| Dish-name error rate unit-tested on hand-made cases (alias, misspelling, missing) | Done | `test_dishes.py` |
| Test speakers listed in `evals/asr/TEST_SPEAKERS.txt` | File exists, empty | `record.sh` adds each speaker on their first kept clip |

Failure mode guarded against ("script differences counted as errors"): `test_every_prompt_scores_zero_errors_across_scripts`; "an engine that can't hear dal makhani" is guarded only once the real table exists.

Verified by hand: both faster-whisper models load from the pinned weights and transcribe a clip from Windows' offline TTS ("One butter chicken, two garlic naan and one dal makhani, please."); small in `hi` mode returned Devanagari, large-v3-turbo returned Roman with digits and, in `hi` mode, `dalmachani` for dal makhani. `test_local_models.py` keeps the real-weights path tested on this machine.

Verified live (2026-12-08, `scripts/asr.sh live -k sarvam`): Sarvam TTS made a clip of "एक मसाला चाय और दो समोसे" and Sarvam STT (`saaras:v4`, codemix) heard "1 मसाला चाय और 2 समोसे।".

Verified live (2026-12-08): Groq `whisper-large-v3` heard the same clip word for word ("एक मसाला चाय और दो समोसे।"). ElevenLabs `scribe_v3` with all 77 menu keyterms (sent as repeated form fields) heard "1 मसाला चाय और 2 समोसे।"; its API key needs Speech to Text permission (a key without it gets HTTP 401 `missing the permission speech_to_text`).

Verified live (2026-12-08): Deepgram `nova-3` `multi` with `hi,en` hints and 62 menu-word keyterms heard "एक मसाला चाय और दो समोसे." The first attempt sent all 77 dish names and got HTTP 400 (500-token keyterm cap); see RETRO and DECISIONS for the switch to distinct menu words and the token estimate.

Not verified: microphone capture on real hardware, live calls to OpenAI (no key), anything on real recordings (accuracy and latency). For the three newest providers the request shapes come from their docs and are tested against faked transports only; the least certain parts (ElevenLabs `keyterms` as repeated form fields, Deepgram keyterms with `multi`) are what the live tests exercise first.

### Synthetic results (2026-12-08): synthetic audio only, never enough alone to pick an engine

600 clips: 100 prompts read by 6 Sarvam `bulbul:v4-flash` voices, 28.7 min. Results files `evals/results/asr/20261208T164906Z.*` (API engines) and `20261208T182003Z.*` (Groq re-run after the latency fix; the first file's Groq latency is wrong, see RETRO), `20261208T230414Z.*` (fw-small), `20261209T222342Z.*` (fw-large-v3-turbo). WER and dish errors are per corpus; latency is one request at a time from this laptop.

| Engine | WER | CER | Dish-name error | p50 | p95 |
|---|---:|---:|---:|---:|---:|
| elevenlabs-scribe-v3-menu-hints | 0.3% | 0.1% | 0.1% (1/858) | 740 ms | 1,066 ms |
| sarvam-saaras-v4-translit | 0.4% | 0.3% | 0.5% (4/858) | 278 ms | 396 ms |
| sarvam-saaras-v4-codemix | 0.6% | 0.2% | 0.5% (4/858) | 277 ms | 387 ms |
| elevenlabs-scribe-v3 | 0.6% | 0.3% | 1.5% (13/858) | 694 ms | 1,036 ms |
| deepgram-nova3-hi | 2.8% | 1.3% | 1.2% (10/858) | 553 ms | 761 ms |
| groq-whisper-large-v3 | 6.8% | 1.8% | 2.7% (23/858) | 489 ms | 696 ms |
| deepgram-nova3-multi-menu-hints | 9.2% | 7.8% | 11.3% (97/858) | 839 ms | 1,466 ms |
| fw-large-v3-turbo (local CPU, int8) | 9.2% | 2.9% | 5.8% (50/858) | 15,223 ms | 26,490 ms |
| deepgram-nova3-multi | 9.6% | 8.3% | 11.0% (94/858) | 628 ms | 992 ms |
| fw-small (local CPU, int8) | 27.5% | 9.4% | 14.8% (127/858) | 4,865 ms | 9,925 ms |

No engine failed a clip. The first API run predates the Retries column: Groq took over 2 s on 525 of 600 calls (retries, hence the re-run); every other engine on at most 3, too few to move p50 or p95. The local models run on this laptop's CPU (int8, beam 5) alongside other work, so their latency is a rough figure. fw-large-v3-turbo was lost three times to restarts mid-run before the runner could resume (see RETRO); its row is one uninterrupted run on committed code.

Read with care:

- **Sarvam voiced the clips and Sarvam transcribes them best.** Same vendor at both ends may favour it; only the real-recordings table can settle that.
- **Deepgram `multi` drops the opening word or two on 66 of 600 clips** (e.g. "मैंगो लस्सी के साथ…" heard as "लस्सी के साथ…"); `hi` mode never does on the same audio. The synthetic clips start speech ~20 ms in. Re-sending 12 of the clipped clips with 500 ms of leading silence fixed all 12 (one-off probe, not in the results). Its keyterms cannot help a word it never transcribes, which is why the hint config is no better.
- **Menu hints help ElevenLabs**: dish misses 13 → 1.
- **fw-small is far behind every API engine** on the same clips (WER 27.5%, 127 of 858 dish names missed) and takes ~5 s per clip on this CPU.
- **fw-large-v3-turbo is far better than fw-small but behind Groq's hosted Whisper large-v3** (WER 9.2% vs 6.8%, 50 vs 23 of 858 dish names missed), and takes 15 s (p50) for clips that average 2.9 s, about 5x slower than real time on this laptop's CPU: not usable for a live call without a GPU.
- **Groq Whisper** mostly misspells English-origin dish words in Devanagari ("अमरिच्छरी फिश", "mix weight").

## How to run

```bash
scripts/dev.sh            # creates/extends .env, starts infra, migrates + seeds, starts services
DEV_DETACH=1 scripts/dev.sh   # same, but return instead of following logs
scripts/dev.sh --trace    # same, traced in Jaeger at http://127.0.0.1:16686
scripts/dev.sh stop       # stop services;  scripts/dev.sh down  also stops infra
scripts/test.sh           # compose Postgres + pytest (REQUIRE_PG=1) + vitest; ~2.5 min
scripts/e2e.sh [--keep]   # one spoken order through all six services; ~1 min after the builds
scripts/lint.sh           # ruff, mypy strict, eslint, tsc, CRLF, exec bit, gitleaks
scripts/db-reset.sh       # drop + recreate local DB, migrate, seed; refuses non-loopback hosts
uv run python -m orderbol_core.seed            # re-apply the seed (DATABASE_URL)
uv run alembic -c services/core/alembic.ini upgrade head
```

Inside the core image: `alembic -c /app/core/alembic.ini upgrade head` and `python -m orderbol_core.seed --file /app/core/seed/chulha.yaml`.

Try the API: core's Swagger UI at `http://127.0.0.1:8001/docs`; every route needs `Authorization: Bearer <INTERNAL_TOKEN_...>` from `.env`.

P06 (voice; core, agent and voice running via `scripts/dev.sh`, plus `pnpm --filter @orderbol/web dev`):

```bash
scripts/voice.sh models          # Silero VAD v6.3, 2.2 MB from GitHub (asks first); restart voice after
scripts/voice.sh live            # Sarvam TTS + each configured STT on one synthetic sentence (paid, asks)
scripts/voice.sh retention       # delete calls and recordings older than RETENTION_DAYS
# open http://localhost:3000/call?table=3 (or /call for takeaway); allow the microphone after the notice
curl -s -H "Authorization: Bearer $INTERNAL_TOKEN_GATEWAY" "http://127.0.0.1:8001/calls?limit=20"   # call log + p50/p95
uv run --frozen pytest services/voice/tests -s   # prints the load test's lag numbers
```

P05 (order agent; core and MCP must be running, `scripts/dev.sh` starts them):

```bash
curl -s http://127.0.0.1:8003/healthz
uv run --frozen uvicorn orderbol_agent.main:app --port 8003 --loop asyncio:SelectorEventLoop  # Windows needs the selector loop
uv run --frozen python -m orderbol_evals.cli agent check   # conversations vs the menu seed
scripts/eval.sh agent --provider openai --limit 3          # paid smoke run (asks first); results/raw only
scripts/eval.sh agent                                      # both providers, 40 conversations each (paid, asks first)
LIVE=1 uv run --frozen pytest services/agent/tests/test_llm.py  # one live round trip per keyed provider
```

P04 (MCP server; core must be running, `scripts/dev.sh` starts both):

```bash
curl -s http://127.0.0.1:8002/healthz                     # MCP service up (HTTP at /mcp, bearer)
uv run --frozen python -m orderbol_mcp.stdio --env-file .env   # stdio, for Claude Desktop / Inspector
UPDATE_SNAPSHOTS=1 uv run --frozen pytest services/mcp/tests/test_contract.py  # after a deliberate tool change
```

Claude Desktop and MCP Inspector setup: `docs/mcp.md`.

P03 (menu search):

```bash
scripts/search.sh models             # download pinned multilingual-e5-small (~490 MB, asks first)
scripts/search.sh refresh            # rebuild search terms, embed changed dishes (also run by dev.sh)
scripts/search.sh query "kuch bina pyaaz-lehsun ka"   # what search and resolve return
scripts/eval.sh menu_search          # reported sets; writes evals/results/menu_search/<stamp>.*
scripts/eval.sh menu_search --dataset dev            # tuning sets; results/raw only, never reported
scripts/eval.sh menu_search --embedder e5 --embedder openai   # adds OpenAI (paid; shows estimate, asks)
LIVE=1 uv run pytest services/core/tests/test_search_live.py   # real e5 (and OpenAI if keyed)
```

P08 (the project's own speech model; order of work in `ml/asr/README.md`):

```bash
scripts/finetune.sh sentences --check   # is ml/asr/sentences.csv up to date?
scripts/finetune.sh record --speaker T01
scripts/finetune.sh prepare             # collect, split, refuse leakage; leakage = check again
scripts/finetune.sh smoke               # tiny random model from training to CTranslate2, CPU
```

P02 (speech recognition):

```bash
scripts/asr.sh check                 # manifest, prompts, consent and audio consistent?
scripts/asr.sh models                # download pinned faster-whisper weights (~2.1 GB, asks first)
scripts/record.sh --list-devices
scripts/record.sh --speaker S01      # consent on first use, then ~30 prompts; Enter/s/q
scripts/asr.sh synth                 # synthetic set via Sarvam TTS (paid, asks first, resumable)
scripts/eval.sh asr                  # all engines, real + synthetic; asks before paid engines
scripts/eval.sh asr --engine fw-small --source real --limit 10   # cheap smoke run
scripts/asr.sh delete --speaker S01  # withdrawal: delete all of S01's data (asks first)
scripts/asr.sh live                  # paid smoke tests for every key in .env, a few paise each (asks first)
scripts/asr.sh live --yes -k groq    # one provider; prints what the engine heard
```

An interrupted `scripts/eval.sh asr` run (crash, reboot) resumes when the same command is run again: each clip's result is saved under `evals/results/raw/asr/checkpoints/` (gitignored) as soon as it is scored, and the file is deleted once the results are written. `--fresh` starts over.

## Hazards in play

- **Use `127.0.0.1`, not `localhost`, for local DSNs and service URLs** on Windows: `localhost` tries `::1` first and costs ~2 s per new connection. `.env.example` now uses `127.0.0.1`; an older `.env` may still say `localhost` (edit it by hand: `ensure_env` never rewrites existing values).
- **Confirmation key rotation**: add `k2:<secret>` to `CONFIRM_TOKEN_KEYS`, set `CONFIRM_TOKEN_ACTIVE_KID=k2`, restart core, and remove `k1` only after `CONFIRM_TOKEN_TTL_SECONDS` has passed. Secrets must be ≥ 32 bytes; core refuses to start otherwise.
- **Re-seeding** keeps staff-set availability, updates prices, deletes options removed from the YAML and marks removed items unavailable. A cart line whose option was deleted makes that cart return 409 `OPTIONS_CHANGED` until the line is removed.
- **Host ports stay below 49152** (Windows' dynamic range): WinNAT/Hyper-V reserves port blocks inside it at boot, and Docker then silently fails to publish a port in a reserved block (Postgres on 55432 vanished after a reboot on 2026-12-09). Postgres is on 45432, Redis on 46379; port 5678 is held by another project's n8n container (`infra-n8n-1`), so this machine's `.env` uses `N8N_HOST_PORT=45678`. If a published port vanishes, check `netsh int ipv4 show excludedportrange protocol=tcp` first. An older `.env` still on 55432/56379 needs its port lines edited by hand, then `docker compose -f infra/docker-compose.yml --env-file .env up -d --force-recreate postgres redis n8n`.
- **CRLF from Python on Windows**: `Path.write_text()` writes CRLF; use `write_bytes` or `newline="\n"`. Edit shell scripts directly, never via escaped Python strings.
- **FastAPI + `from __future__ import annotations`**: route modules (`main.py`, `api/routes.py`) must not use the future import.
- **Postgres init scripts run once**; a broken init needs `down -v` (destroys local data).
- **Windows console encoding**: printing `₹` or Devanagari from Python needs `PYTHONIOENCODING=utf-8`.
- Real environment variables win over `.env`; `test.sh` forces `REQUIRE_PG=1`. The test fixtures refuse a test database whose name does not end in `_test`.
- pnpm 11 `allowBuilds`; `next dev` writes a gitignored `apps/web/AGENTS.md`; `npm` fails at the repo root (`EBADDEVENGINES`).
- **Raw voice recordings and consent records are personal data.** They live only in `data/asr/` (gitignored). Never copy them into the repo, a gist or a public dataset. A withdrawal is `scripts/asr.sh delete --speaker <id>`; then commit the manifest/`TEST_SPEAKERS.txt` change and re-run the eval (old results files still include the speaker in their averages).
- **Paid APIs**: OpenAI, Sarvam, ElevenLabs, Deepgram and Groq keys go in `.env` (never printed; check presence only). Every paid command asks first; `--yes` skips the question, so use it only when the estimate is known. Engines without a key are skipped only if you leave them out with `--engine`.
- **Provider data use (consent v2 depends on these)**: ElevenLabs trains on audio unless "Improve the models for everyone" is off in the account (profile picture, top right > Terms and privacy > Data use; not under Settings > Profile); real clips are refused until `ELEVENLABS_TRAINING_OPT_OUT=true`. Kumar switched it off on 2026-12-08 and set the flag. The opt-out covers only audio sent afterwards; if the account or key ever changes, check the toggle again. Deepgram keeps audio for training unless `mip_opt_out=true` (set in code on every request; never remove it). Groq keeps nothing by default but may log up to 30 days for faults or abuse; turn on Zero Data Retention in its Data Controls if you can. Changing any of this, or adding a provider, needs a new `CONSENT.md` version, and speakers on the older version must consent again.
- **Deepgram keyterm cap**: 500 tokens per request (tokenizer unpublished). The menu-hints config sends distinct menu words minus `keyterm_skip` (62 terms, ≈ 390 tokens by the live probes, 442 by the conservative estimate). If the menu grows, the engine refuses the list before any request; add plain words to `keyterm_skip` in `engines.yaml` and re-run `scripts/asr.sh live -k deepgram`.
- **Groq free tier**: 20 requests/min, 2,000 requests/day, 7,200 audio seconds/hour, 28,800/day. Paced at 18/min: at exactly 20 a 600-clip run fell into ~3 s rate-limit retries after ~40 calls. One run over ~750 clips takes ~45 min of pacing and fits in a day; a second full run the same day may hit the daily cap (failures are counted, not hidden).
- **Prompts and spelling classes are generated**: after editing the seed menu, `templates.yaml`, `spoken_forms.yaml` or `lexicon.yaml`, run `scripts/asr.sh prompts` and `scripts/asr.sh lexicon --write`, review the diff, and remember that changing prompts invalidates recordings of changed prompts (`check` reports them).
- **faster-whisper never decodes files itself here**: its PyAV path breaks with PyAV 19 (`metadata_errors`); the engine passes a float32 array. Keep it that way, or pin PyAV, before changing the engine.
- **Evals extras** (faster-whisper, sounddevice) are installed by the eval scripts with `--inexact`; a plain `uv sync --frozen` removes them again (harmless, the scripts reinstall).

- **MCP Host allowlist**: `/mcp` answers only Host headers in `MCP_ALLOWED_HOSTS` (localhost by default); behind a compose or AWS hostname every request gets 421 until that name is added. The reason shows only in the MCP server's log.
- **MCP tool descriptions are behaviour**: changing a docstring, schema or annotation fails `test_contract.py` until `tool_list.json` is regenerated; review that diff like code.
- **Menu search embeddings**: `EMBEDDING_PROVIDER=local` needs the weights (`scripts/search.sh models`); without them core logs a warning and searches lexically. Switching provider or model re-embeds every dish on the next `scripts/search.sh refresh` (paid with `openai`). Editing a dish's names, aliases, description or category tags makes its vector stale until the refresh runs; stale vectors are ignored, never used.
- **Search eval database**: `scripts/eval.sh menu_search` drops and recreates `<DATABASE_URL db>_eval` (local hosts only). Never point `DATABASE_URL` at anything you would mind losing a sibling `_eval` database of.
- **Agent on Windows needs a selector event loop** (`--loop asyncio:SelectorEventLoop`): psycopg's async mode, used by the checkpointer, fails on the default Proactor loop. Agent tests get it from `pytest_asyncio_loop_factories` in `services/agent/tests/conftest.py`.
- **Agent checkpoints live in schema `langgraph`** and outlive carts: `db-reset.sh` or a test reset removes carts, and a thread that pointed at one starts a new cart (tested). Thread ids are the caller's (`web:<id>`, `table:<n>:<id>`); reusing one resumes that conversation.
- **Agent eval is paid** (both providers by default; upper bound ≈ $11 per provider for the full set at 2026-12-09 prices, most turns cost far less). It shares `<DATABASE_URL db>_eval` with the menu-search eval and recreates it.
- **Voice refuses calls (close 1013) until both engines are configured**: `SARVAM_API_KEY` for TTS, and for STT either `ELEVENLABS_API_KEY` with `ELEVENLABS_TRAINING_OPT_OUT=true` or `VOICE_STT=sarvam`. The reason is in the voice log ("voice not ready").
- **`/ws/call` checks Origin**: a page served from another host or port than `VOICE_ALLOWED_ORIGINS` gets HTTP 403. Add the tunnel's origin when testing from a phone (which needs HTTPS for the microphone anyway).
- **Recordings are personal data**: `data/recordings/` is gitignored; never copy calls out of it. Retention runs daily once the n8n workflows are published (`scripts/n8n-import.sh --publish`, and voice must be running at 03:30 IST); by hand it is `scripts/voice.sh retention`.
- **Barge-in depends on the browser's playback reports**: a client that never reports `done` makes every reply count as unheard, which is safe for read-backs but cuts the agent's memory. Any new client must implement `playback` exactly as `docs/voice-protocol.md` says.
- **Container paths in Git Bash**: an argument such as `--input=/workflows` passed to `docker compose exec` is rewritten to a Windows path. Prefix the command with `MSYS_NO_PATHCONV=1`.
- **The outbox relay delivers one event at a time**: a slow gateway or n8n answer (up to 10 s each) also delays the kitchen screen's next event.
- **Core tests force `EMBEDDING_PROVIDER=none`**: a test that needs vectors injects `HashEmbedder`. Do not let tests depend on the downloaded model.

- **Never delete a folder named by stored data without `RecordingStore`.** It accepts only a call's UUID directly under the recordings folder. On Windows `Path("/x").is_absolute()` is False (RETRO, P13).
- **`infra/aws/services.json` is read by Terraform, by the scripts and by tests.** A new secret of a service goes there and in `.env.example`; then `scripts/aws-secrets.sh`. A task does not start if a key is missing in its secret.
- **Migrations on AWS run while the old version still serves**: add first, remove in a later release.
- **Traces cross service borders by header, and by database column for the outbox.** A new HTTP client must send `outbound_headers()` (Python) or `outboundHeaders()` / `traceHeaders()` (TypeScript), or its calls start a new trace.
- **Putting a value on a span**: numbers, ids and names of things only. Words of a guest or a model do not belong there, even masked.

## Next

Nothing is left that can be built without the owner. In the order that unlocks most: the P05 keys (a real conversation), P02's recordings (every speech decision), then P13 and P14 (a public demo).

Waiting on Kumar for **P15**: an Exotel account (identity check), a number, and the first call by `docs/phone.md`.

Waiting on Kumar for **P08**: P02's recordings first (speakers S01 and up), then training recordings from other people (T01 and up), a Kaggle account with GPU hours, and about 8 GB of downloads there. Then the steps in `ml/asr/README.md`.

Waiting on Kumar for **P02's synthetic set**: the question about Sarvam's terms at the top of this file.

Waiting on Kumar for **P14**: a Turnstile widget (free) and its two keys, `PRIVACY_CONTACT_EMAIL`, the stack of P13, a friend, and the video.

One question of wording: a guest who speaks Hinglish hears the read-back in English ("Your order: 2 Butter Naan. … Shall I place the order?"), because phase P01 asked for English and Hindi only. Replies before and after it are Hinglish. Should core get a third read-back text?

Waiting on Kumar for **P13**: an AWS account, a domain whose DNS can be edited, a Vercel account, and an OK for the cost. Then follow "First time" in `docs/aws.md`.

Waiting on Kumar for **P11**:

1. To receive the digest and error alerts: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`, or `OWNER_WHATSAPP_PHONE` once WhatsApp works.
2. To switch the automations on in the dev stack: `scripts/n8n-import.sh --publish`. This also starts the daily deletion of calls and recordings older than `RETENTION_DAYS`.

Waiting on Kumar for **P10**: Google OAuth client (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`), `STAFF_OWNER_EMAILS`, and `STAFF_KITCHEN_EMAILS` in `.env` for a live browser sign-in walkthrough of `/kitchen`, `/kitchen/menu`, `/owner`, and `/owner/calls`.

Waiting on Kumar for **P09**: Meta WhatsApp Business test number + approved templates (`order_confirmation`, `payment_received`), Razorpay test keys (`rzp_test_...`), and a stable HTTPS tunnel to verify live "placed" and "paid" WhatsApp messages (DoD box 1).

Waiting on Kumar for **P06**:

1. **STT pick (phase ASK)**: keep ElevenLabs Scribe v3 with menu keyterms (synthetic winner) or switch to Sarvam Saaras v4 (`VOICE_STT=sarvam`; faster, p50 ~280 ms vs 740 ms, dish-name error 0.5 % vs 0.1 % on synthetic audio). Real recordings (P02) should decide it.
2. **TTS comparison (phase build item 5)**: put `OPENAI_API_KEY` in `.env`, then listen to 20 sample replies from each engine and pick. The OpenAI TTS engine is not built yet; it comes with that key.
3. **OK to download Silero VAD** (`scripts/voice.sh models`, 2.2 MB, MIT, from GitHub), then rerun `uv run --frozen pytest services/voice/tests/test_load.py -s` to record lag with the real VAD.
4. **OK for `scripts/voice.sh live`** (a few paise: one Sarvam TTS sentence, one transcription per STT engine).
5. **The video and 10 live calls** (DoD boxes 1–2): need the P05 LLM keys. Then `scripts/dev.sh`, open `/call?table=3`, place a full order on video, make 10 scripted calls, and read p50/p95 from `GET /calls`.

Waiting on Kumar for **P05** (DoD box 1): put `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` in `.env` and OK the spend (upper bound $11.17 per provider, $22.34 for both, at the 2026-12-09 prices in `evals/agent/prices.yaml`; turns that rules answer, such as "bas itna" and "haan", call no model, so the real figure is lower). Then `scripts/eval.sh agent --provider openai --limit 3` as a smoke run, `scripts/eval.sh agent`, commit `evals/results/agent/<stamp>.*`, and tick the box only if read-back compliance is 100% and unsafe claims spoken are 0.

Waiting on Kumar for **P04** (DoD box 4): add the `orderbol` entry from `docs/mcp.md` to Claude Desktop's config, run `scripts/dev.sh`, walk the five steps there (build a cart, read back, a made-up token refused, a stale token refused after a change, a proper yes placed), and save the screenshot as `docs/images/p04-claude-desktop.png`. Then tick the box.

Waiting on Kumar for **P03**: put `OPENAI_API_KEY` in `.env` and OK the embedding comparison (upper bound under $0.001: 77 dish texts plus ~100 queries), then `scripts/eval.sh menu_search --embedder e5 --embedder openai`, commit the results, and keep or switch `EMBEDDING_PROVIDER` by the vector/hybrid rows.

Still open for **P02**. Needed from Kumar, in this order:

1. **API keys**: Sarvam, Groq, ElevenLabs and Deepgram are in and verified live. ElevenLabs training opt-out done (2026-12-08; `ELEVENLABS_TRAINING_OPT_OUT=true`, and the eval gate no longer refuses real clips). Still missing: `OPENAI_API_KEY` (paid, optional; without it, leave the two OpenAI engines out with `--engine`). Put keys in `.env` yourself (the next script run adds the empty lines; nothing prints them).
2. **OK for paid spend** (estimates at 2026-12-07 list prices, excl. GST, over ~10 min real + ~35 min synthetic): synthetic set 20,892 characters ≈ ₹42; Sarvam STT 2 modes ≈ ₹45 (Sarvam's ₹100 signup credit may cover it); OpenAI 2 configs ≈ $0.41 (≈ ₹38). Total ≈ ₹125. The new providers add ≈ ₹126 at list price (ElevenLabs 2 configs ≈ ₹31, Deepgram 3 configs ≈ ₹74, Groq ≈ ₹21 with the 10 s minimum) but should cost nothing within ElevenLabs' free 4.5 h/month, Deepgram's $200 credit and Groq's free tier. Each command shows its own estimate before spending.
3. **5+ consenting adult speakers**, ~30 prompts each (`scripts/record.sh --speaker S01` … `S05`), 150+ utterances in total. Read them CONSENT.md (v2) first; the helper records consent.

Then: `scripts/asr.sh check`, `scripts/eval.sh asr` (plan for the local models' CPU time: on this laptop the 600 synthetic clips, 28.7 min of audio, took about 1 h with fw-small and 2 h 45 min with fw-large-v3-turbo; an interrupted run resumes; start with `--source real`), commit the results JSON/markdown and the manifest, tick the DoD items that are then true, and **ASK** Kumar which engine becomes pipeline A's default after he sees the real-recordings table.

The repo is public: never commit recordings, consent records, `.env` or raw results (all gitignored); commit author emails are visible.

## Later

- Tighten cart/order callers to the services that really call them now that the agent graph is fixed (the agent reaches core only through MCP; voice and gateway call the agent).
- Agent replies stream per sentence; if P06 latency needs it, stream the first sentence's tokens to TTS.
- Menu search: compound words heard without a space ("फिशकरी", "बटनान") are not split; consider a joined-term trigram match with new dev examples. Generic aliases (`lassi` → sweet lassi) decide short fragments; revisit with the restaurant. Cross-encoder rerank only if a future eval shows a gain.
- Cart `abandoned` status is in the schema but nothing sets it yet (needs a scheduled job in n8n, not an in-process scheduler).
- Notifications (P11): a provider error after the event is recorded loses that message. If that matters for "ready", let the gateway release the event on a definite failure.
- n8n webhook: every unsigned request to a reachable webhook raises an error alert; keep n8n off the public edge or rate-limit it.
- Outbox relay: publish to Redis first for the whole batch, so slow deliveries cannot delay the kitchen screen.
- Faster DB tests: the per-test reset (truncate, seed upsert, fresh engines) dominates core test time.
- shadcn/ui and Auth.js (P10); mypy over test code; shellcheck in `lint.sh`; deliberate upgrades (pnpm 12, uv 0.13, TypeScript 7).
- Streaming STT (P06): the engine protocol here is batch-only, one clip at a time.
- Pipeline A (P06): if Deepgram `multi` is used, send at least ~0.5 s of audio before speech onset (VAD pre-roll); it dropped opening words on synthetic clips that start ~20 ms in. Re-check on real recordings first.
- Synthetic set: if it is ever regenerated, pad each clip with ~0.5 s of leading silence, as a browser capture would have.
- Voice: signed table tokens (a guest can claim any table). Passes and limits exist since P14, only while the demo is public.
- Web: on a phone the captions run off the screen during a long call; the page does not scroll with them.
- Web: a script policy (CSP with a nonce); today the header only forbids framing.
- Voice: when the guest starts speaking while the previous utterance is still in STT, both utterances go to the agent in turn; consider merging them.
- Voice: synthesize sentence n+1 while sentence n plays (TTS pipelining), and stream the first sentence's tokens to TTS if `llm_first_text` dominates on live calls.
- Voice: the call log is API-only; show calls, transcripts and per-stage p50/p95 in the staff console (P10).
- Voice: `played_ms` counts samples handed to the audio device, so it overstates what was heard by the output latency (tens of ms); subtract `AudioContext.outputLatency` if word-level cuts prove off by one.

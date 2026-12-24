# OrderBol

A Hinglish voice agent that takes restaurant orders: guests speak their order from a table QR code or the web, hear it read back, confirm, and get a WhatsApp confirmation with a test-mode payment link while the kitchen screen updates live.

The demo restaurant, **Chulha & Co.**, is fictional. Payments run in Razorpay test mode only.

![A guest orders two butter naan by voice and the order appears on the kitchen screen](docs/images/demo.gif)

_The guest's page on the left, the kitchen's on the right, filmed in Chrome by [`scripts/e2e.sh`](scripts/e2e.sh). Pages and services are the real ones; the language model is scripted and the voices are tones. A video with real voices will follow ([script](docs/demo-script.md))._

> Status: ordering by voice, WhatsApp confirmation, payment links, the kitchen screen, the automations and the limits for a public demo are built and tested with fakes. Live calls with paid providers have not been made yet, and the AWS stack is described and tested but not running. What is verified and what is not: [`docs/HANDOFF.md`](docs/HANDOFF.md).

## The problem

Guests in India order in two languages at once: "do butter naan, ek paneer tikka, aur teekha kam". Speech recognition fails on exactly the words that matter, the dish names. And a language model that is usually right is not good enough where a wrong total costs money and a wrong answer about nuts can hurt someone.

So here the model only talks. What must be right is decided by code: prices come from the database, and an order cannot be placed without a yes to a read-back that the guest has heard to its end. Longer version: [case study](docs/case-study.md).

## Architecture

```mermaid
flowchart LR
  guest([Guest]) <-->|voice| web["apps/web<br/>Next.js"]
  web <-->|"WebSocket: pipeline A<br/>speech-to-text → agent → speech"| voice["services/voice<br/>FastAPI"]
  caller(["Phone (tested with a fake provider)"]) <-.->|"8 kHz media stream: pipeline A"| voice
  web <-.->|"WebRTC: pipeline B"| realtime["realtime<br/>speech model"]
  voice <-.->|"tools and read-back<br/>stay on the server"| realtime
  voice --> agent["services/agent<br/>LangGraph"]
  agent -->|MCP| mcp["services/mcp"]
  mcp --> core["services/core<br/>menu, carts, orders"]
  voice --> core
  core --> pg[("Postgres<br/>+ pgvector")]
  core -->|outbox events| redis[("Redis")]
  redis --> gateway["services/gateway<br/>Express"]
  gateway -->|live updates| staff([Kitchen and owner])
  gateway <-->|signed webhooks| providers["WhatsApp<br/>Razorpay test mode"]
  gateway --> core
  core -->|status events| n8n["n8n<br/>messages, digest, alerts"]
  n8n --> gateway
```

| Service | Owns | Port |
|---|---|---|
| `apps/web` | Guest call page, kitchen screen, owner's console | 3000 |
| `services/gateway` | Everything public: staff sign-in, limits, webhooks, live updates | 4000 |
| `services/core` | All restaurant data; the only service that writes it | 8001 |
| `services/mcp` | Core's functions as [MCP](https://modelcontextprotocol.io/) tools ([guide](docs/mcp.md)) | 8002 |
| `services/agent` | The conversation graph and the read-back gate | 8003 |
| `services/voice` | Both voice pipelines, recordings, latency and cost per call | 8004 |

## Rules the code enforces

| Rule | How |
|---|---|
| Totals are never guessed | Money is whole paise, computed by core from the database. Models never see a field for it |
| No order without a yes | Placing needs a signed token bound to cart, version and total. Only a read-back creates it, and only a yes to a read-back heard to its end uses it |
| No order twice, none from an old cart | Idempotency keys and versions, tested with parallel requests against a real Postgres |
| No promise about allergies | The agent states what the menu lists and calls staff. Sentences that promise safety are stopped before they are spoken |
| No recording without notice | The microphone opens after the notice has played. Calls are deleted after 30 days, or by the guest at once |
| Guests' words are data | They cannot give the agent tools or change its rules. Phone numbers are masked in logs and traces |
| Strangers cannot run up a bill | The public demo needs an invite code and a bot check, a call ends after three minutes, and a daily budget pauses everything |

All twelve rules: [`CLAUDE.md`](CLAUDE.md). What a stranger can reach, and what protects it: [`docs/security.md`](docs/security.md).

## How to run

Prerequisites: Docker Desktop, [uv](https://docs.astral.sh/uv/) 0.12.1, [pnpm](https://pnpm.io/) 11.10.0, Git Bash on Windows. Node 24 is downloaded by pnpm for this project; your global Node version does not matter.

```bash
scripts/dev.sh          # infra (postgres, redis, n8n) + all six services; prints a health table
scripts/dev.sh --trace  # the same, with every request traced in Jaeger (http://127.0.0.1:16686)
scripts/dev.sh stop     # stop the services (infra keeps running)
scripts/test.sh         # unit + integration tests against a real Postgres
scripts/e2e.sh          # one spoken order through all six services, no keys needed
scripts/e2e.sh --demo --browser   # the same in Chrome, as a guest of the public demo
scripts/e2e.sh --phone  # the same as a phone call (docs/phone.md)
scripts/lint.sh         # ruff, mypy, eslint, tsc, line endings, gitleaks
scripts/infra-check.sh  # the AWS stack, planned against a pretend AWS
scripts/audit.sh        # known vulnerabilities in the dependencies
scripts/db-reset.sh     # drop and recreate the local database (refuses non-local DSNs)
```

The first run creates `.env` from `.env.example` with fresh random secrets. To run it on AWS (about $0.18 an hour, paused between demos): [`docs/aws.md`](docs/aws.md).

## One call, one trace

Every request of a call is in one trace, from the page to the kitchen's event ([OpenTelemetry](https://opentelemetry.io/)). Phone numbers are masked before anything is exported, and no span holds what was said. The picture is a full order of three turns made by `scripts/e2e.sh`: real services, scripted language model, fake speech. The red rows are WhatsApp deliveries that wait for credentials.

<details><summary>Trace of one order (105 spans, six services)</summary>

![Trace of one voice order across all six services](docs/images/trace-one-call.png)

</details>

The owner's call log shows what each call used and an estimate of its cost, from [dated list prices](services/voice/src/orderbol_voice/prices.toml):

![Owner's call log with the usage of one call](docs/images/owner-call-log.png)

## Evaluation results

Every table below is written by `scripts/report.sh` from the result files in [`evals/results`](evals/results), and a test fails if the two disagree. Audio made by text-to-speech is always labelled and never mixed with real recordings.

### Speech recognition

<!-- report:asr:start -->
**Synthetic (text-to-speech) audio: easier than real guests, not a claim** (600 utterances, 6 voices)

| Engine | Dish-name error | WER | p50 / p95 latency | Cost per minute |
|---|---:|---:|---:|---:|
| elevenlabs-scribe-v3-menu-hints | 0.1% | 0.3% | 740 ms / 1,066 ms | $0.0041667/min (≈₹0.39) |
| sarvam-saaras-v4-translit | 0.5% | 0.4% | 278 ms / 396 ms | ₹0.49/min |
| sarvam-saaras-v4-codemix | 0.5% | 0.6% | 277 ms / 387 ms | ₹0.49/min |
| deepgram-nova3-hi | 1.2% | 2.8% | 553 ms / 761 ms | $0.0048/min (≈₹0.45) |
| elevenlabs-scribe-v3 | 1.5% | 0.6% | 694 ms / 1,036 ms | $0.0033333/min (≈₹0.31) |
| groq-whisper-large-v3 | 2.7% | 6.8% | 489 ms / 696 ms | $0.00185/min (≈₹0.17) |
| fw-large-v3-turbo | 5.8% | 9.2% | 15,223 ms / 26,490 ms | local |
| deepgram-nova3-multi | 11.0% | 9.6% | 628 ms / 992 ms | $0.0058/min (≈₹0.54) |
| deepgram-nova3-multi-menu-hints | 11.3% | 9.2% | 839 ms / 1,466 ms | $0.0071/min (≈₹0.66) |
| fw-small | 14.8% | 27.5% | 4,865 ms / 9,925 ms | local |

Dataset: `evals/asr/manifest.csv` sha256 `3afea6eff40f`, normaliser v1. Run 2026-12-08 to 2026-12-09. Results: [20261208T164906Z](evals/results/asr/20261208T164906Z.json), [20261208T182003Z](evals/results/asr/20261208T182003Z.json), [20261208T230414Z](evals/results/asr/20261208T230414Z.json), [20261209T222342Z](evals/results/asr/20261209T222342Z.json).

No real recordings yet: they need consenting speakers.
<!-- report:asr:end -->

### Menu search

<!-- report:menu_search:start -->
| Search | recall@5 | MRR | Filter violations | Misheard names: usable / wrong | p50 / p95 |
|---|---:|---:|---:|---:|---:|
| lexical | 0.918 | 0.926 | 0 | 77.5% / 5.0% | 14 ms / 20 ms |
| vector:e5 | 0.912 | 0.937 | 0 | n/a | 8 ms / 13 ms |
| hybrid:e5 | 0.961 | 0.974 | 0 | 80.0% / 5.0% | 18 ms / 27 ms |

Dataset: `evals/menu_search/queries.yaml` sha256 `d402b71db959`, `evals/menu_search/resolve.yaml` sha256 `8aae500bdad8`; 60 written queries, 40 misheard dish names (synthetic: P02 clips voiced by Sarvam bulbul:v4-flash (TTS), not real speech). Run 2026-12-09. Results: [20261209T085205Z](evals/results/menu_search/20261209T085205Z.json).
<!-- report:menu_search:end -->

### Order agent

<!-- report:agent:start -->
_Not run yet: it needs a paid language-model key (`scripts/eval.sh agent`)._
<!-- report:agent:end -->

### Voice pipelines

<!-- report:voice:start -->
_Not run yet: it needs the ten scripted calls, spoken by a person to each pipeline (`scripts/eval.sh voice`). Pipeline C was not built._
<!-- report:voice:end -->

### Cost per call

<!-- report:cost:start -->
_Not measured yet: it comes from the same ten calls per pipeline. Every call already stores what it used and its estimated cost, shown in the owner's call log._
<!-- report:cost:end -->

## What broke and how it was fixed

Six of the entries in [`docs/RETRO.md`](docs/RETRO.md), which has every real problem with its cause and lesson:

| What happened | Why | What changed |
|---|---|---|
| "Order placed" could never appear on the guest's page | Core sends order numbers as text, the page expected a number and dropped the message. Both sides had tested with the same made-up value | Fakes use values copied from the real producer; one test runs all six services together |
| A guest who said yes after interrupting the read-back could have confirmed something they never heard | The agent remembered the whole reply, not the part that was played | Memory is cut to the words that were played. A yes to an unfinished read-back reads it again |
| A WhatsApp number typed after ordering was called invalid | The order closes the cart, core refused the number for the closed cart, and the service reported every refusal as a bad number | The number goes to the order. The first run of the whole system found it |
| A security test started a recursive delete on the root of the disk. Nothing was lost | `/etc` is not an absolute path on Windows, so the check let it through to code that really deletes | Only a call's own id can name a folder that is deleted |
| "No secrets found", after scanning zero commits | The scanner saw no history in a git worktree | The check reads the count and not only the exit code |
| Deleting a call gave its cost back to the demo's daily budget | The budget was the sum of the calls that still exist | A deleted call leaves its cost in the day's sum |

# OrderBol — Build plan

Sixteen phases, each ending in something that runs and a test that proves its failure mode is guarded. Phases run in order; each one's file in `docs/phases/` is the prompt.

## Phases

| ID | Phase | Outcome | Needs |
|---|---|---|---|
| P00 | Foundation and accounts | Monorepo, local stack, CI, guard scripts, accounts started | — |
| P01 | Order engine and menu data | Cart engine with paise totals, read-back token, idempotent orders, outbox | P00 |
| P02 | Speech-recognition baseline | Hinglish test set and an engine comparison table, before any voice code | P01 (menu) |
| P03 | Menu search | Hybrid lexical + vector search with hard diet filters and dish resolution | P01 |
| P04 | MCP server | Tools and resources over core, usable from Claude Desktop | P01, P03 |
| P05 | Order agent (text) | LangGraph agent with a code-enforced read-back gate and evals | P04 |
| P06 | Voice pipeline A | Cascaded VAD → STT → agent → TTS over WebSockets, barge-in, latency marks | P02, P05 |
| P07 | Voice pipeline B (+C) | Realtime speech-to-speech over WebRTC with server-side tools; A vs B comparison | P06 |
| P08 | Whisper fine-tune | LoRA-tuned Whisper for Hinglish dish names, served in pipeline A | P02, P06 |
| P09 | WhatsApp and payment links | Template confirmations, Razorpay test links, verified webhooks | P01, P05 |
| P10 | Staff console and kitchen screen | Google sign-in, live kitchen board, availability toggle, call log | P09 |
| P11 | n8n automations | Status messages, daily digest, abandoned-cart nudge, error alerts | P09, P10 |
| P12 | Observability, cost and eval reports | Traces across services, cost per call, README tables from scripts | P07, P11 |
| P13 | AWS deployment | Terraform, ECS Fargate, RDS, S3, SQS, OIDC deploys, cost controls | P12 |
| P14 | Demo hardening and portfolio | Public demo with spend caps, privacy page, README, video, case study | P13 |
| P15 | Phone line (stretch) | Real Indian phone number into pipeline A or B | P14 |

## Start these now (lead times)

Do these by hand alongside P00; some take days.

- [ ] OpenAI API key with a monthly budget limit set in the dashboard.
- [ ] Anthropic API key (the agent supports both providers).
- [ ] Sarvam API key (Indian speech-to-text baseline).
- [ ] New Meta developer app + WhatsApp test number for OrderBol (separate from any other project). Register your own phone as a test recipient.
- [ ] Submit two **utility** templates now: `order_confirmation` and `order_status`. Put variables after leading words, never a bare number first.
- [ ] Razorpay account in test mode; note the webhook secret.
- [ ] Google Cloud OAuth client (staff sign-in).
- [ ] Kaggle account phone-verified for GPU.
- [ ] AWS account with a budget alarm (used from P13).
- [ ] Langfuse project (cloud free tier, or self-host decided in P12).
- [ ] Private GitHub repo. It goes public only in P14 after a history secret scan.
- [ ] Recruit 5+ people willing to record order phrases for P02 and P08, with written consent.

## Kickoff prompt for every phase

```
Read CLAUDE.md, docs/HANDOFF.md and docs/phases/<PXX-file>.md.
Plan first: files you will create or change, tests you will write, decisions you will make.
After I approve the plan, implement the phase to its Definition of done. Do not start the next phase.
Finish by running scripts/test.sh, updating HANDOFF, RETRO and DECISIONS,
and listing exactly what you verified and what you could not verify.
```

## Review prompt after every phase

Run in a fresh session so the reviewer hasn't seen the work being produced.

```
Read CLAUDE.md and docs/phases/<PXX-file>.md. Review this phase's diff (git log for the phase).
Try to break its "Failure mode guarded against" and every invariant it touches (I1–I12).
Check each Definition-of-done box against evidence (test names, outputs), not claims.
Report findings ranked by severity. Do not fix anything.
```

## Global definition of done (every phase)

- `scripts/test.sh` and `scripts/lint.sh` green locally and in CI.
- The phase's failure-mode test exists and fails if the guard is removed.
- `.env.example` updated for any new setting.
- HANDOFF, RETRO and DECISIONS updated; external API versions and doc links recorded.
- Report lists verified vs not verified.

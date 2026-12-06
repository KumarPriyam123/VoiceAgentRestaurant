# P12 — Observability, cost and eval reports

**Goal:** one trace shows a whole voice turn across services, every call has a cost, and every README number regenerates from a script.

**Read first:** CLAUDE.md (I7, I11); current OpenTelemetry and Langfuse docs.

## Build

1. OpenTelemetry tracing across web → gateway → voice → agent → mcp → core, with `call_id` on every span. Langfuse for LLM spans; phone numbers redacted before export.
2. Cost per call: tokens and audio seconds per provider × a dated price table in config; stored on `calls`.
3. `scripts/eval.sh all` runs ASR, menu search, agent and voice suites; a nightly GitHub Action runs the suites that need no live APIs.
4. `scripts/report.sh` writes README tables (ASR, menu search, agent, voice A vs B vs C, cost per call) from the latest results, each stamped with dataset version and date.
5. Alerts: error rate, voice p95 latency, daily spend over a threshold.

## Out of scope

AWS-specific monitoring (P13).

## Definition of done

- [ ] A screenshot of one trace covering a full voice turn across all services, in `docs/`.
- [ ] `scripts/report.sh` run twice on the same results produces identical README tables (test).
- [ ] Cost per call shown in the call log and matches a hand calculation for one call.
- [ ] No phone number in any exported span (test).

## Failure mode guarded against

README numbers nobody can reproduce, and API spend growing without anyone noticing.

# P14 — Demo hardening and portfolio packaging

**Goal:** a stranger with an invite code can place a test order by voice, nobody can drain your API credits, and the repo tells the story on its own.

**Read first:** CLAUDE.md (all invariants); `docs/RETRO.md` (raw material for the README).

## Build

1. Public demo mode: invite codes, per-IP and per-code rate limits, 3-minute call cap, a bot check on the call page, and a daily spend cap that pauses the demo with a friendly message.
2. Privacy page: what is recorded, retention period, contact, and delete-my-data by call id.
3. README: problem, demo GIF, architecture diagram, invariants, eval tables (from `scripts/report.sh`), cost per call, how to run, "what broke and how I fixed it" (from RETRO).
4. `docs/demo-script.md`: a 3-minute video script (dine-in voice order → WhatsApp confirmation → kitchen screen → call log with latency and cost). Record it.
5. `docs/case-study.md`: portfolio page content: problem, architecture, hard decisions, evals, lessons.
6. Security pass: dependency audit, gitleaks over full history, OWASP checklist for the gateway. Then make the repo public.

## Out of scope

New features.

## Definition of done

- [ ] A friend outside the project places an order using only an invite code. _Not done: needs the running stack and provider keys. The same path is checked in Chrome by `scripts/e2e.sh --demo --browser`._
- [x] Spend cap tested: exceeding it pauses voice and shows the message. _`services/core/tests/test_demo_access.py`, `scripts/e2e.sh --demo`; the message was seen on the page._
- [x] History secret scan clean; repo public. _gitleaks 8.30.1 over all branches, 2026-12-24._
- [ ] Video recorded and linked in README. _Not done: script in `docs/demo-script.md`; the README shows a film with a scripted model._

## Failure mode guarded against

Abuse draining API credits or exposing recordings once the demo is public.

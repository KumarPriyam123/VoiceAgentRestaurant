# P10 — Staff console and kitchen screen

**Goal:** kitchen staff see orders live and move them through stages, and owners see calls and quality, with nothing reachable without sign-in.

**Read first:** CLAUDE.md (I1, I7; order state machine); current Auth.js docs.

## Build

1. Auth.js with Google; staff email allowlist in config; roles `owner` and `kitchen`. The gateway verifies the session JWT (issuer, audience, expiry) on every staff route.
2. Kitchen board: columns placed / accepted / preparing / ready. Live updates over SSE from the gateway (Redis pub/sub of outbox events); reconnect with `Last-Event-ID` and resync from `GET /orders?since=`. Every transition sends `expected_version`; a 409 triggers a refetch, never an overwrite.
3. Menu availability toggle ("86" an item) that takes effect in search and the agent immediately.
4. Call log: transcript, pipeline, latency marks, cost, outcome, audio playback through short-lived signed URLs, flag-for-review.
5. Owner dashboard: today's orders, test-mode revenue, voice latency p50/p95, latest eval scores.
6. Kitchen-tablet friendly: large touch targets, readable at a distance, dark mode.

## Out of scope

n8n (P11), deployment (P13).

## Definition of done

- [ ] Two tabs stay consistent under rapid transitions; a stale update is rejected and the board refetches (test).
- [ ] Every staff route rejects unauthenticated and non-allowlisted users (tests).
- [ ] Marking an item unavailable stops the agent offering it within one turn (test).
- [ ] SSE reconnect after a dropped connection shows no missing or duplicate orders (test).

## Failure mode guarded against

A stale screen overwriting newer order state, and staff pages or recordings reachable without sign-in.

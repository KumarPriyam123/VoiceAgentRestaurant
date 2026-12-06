# P07 — Voice pipeline B: Realtime over WebRTC (and optional C)

**Goal:** the same ordering experience on OpenAI's speech-to-speech API, with every tool run on the server, and a fair A-vs-B comparison.

**Read first:** CLAUDE.md (I3, I9, hazard on WebRTC tool calls); OpenAI's current docs for the Realtime API (WebRTC, ephemeral client secrets, server-side "sideband" controls) and for GPT-Live. Record models and versions in DECISIONS; these APIs change often.

## Build

1. `services/voice` mints a short-lived client secret with the server key only. Session config: persona and language instructions, the read-back rule, voice, turn detection, input transcription, and tools (the P04 set **without** `place_order`).
2. Browser connects over WebRTC with that secret; captions and cart panel from events.
3. Sideband: the server attaches to the same call over a WebSocket, receives every tool call, and executes it server-side through MCP/core. The browser never executes a tool.
4. Read-back gate on the server: a `confirm_order` tool returns the read-back; a server-side gate (same logic as P05's `confirm_gate`) places the order only after the guest's "yes" in a later turn.
5. Transcripts, latency marks, token usage and cost per call recorded exactly like pipeline A.
6. Optional pipeline C: a GPT-Live session that delegates reasoning and tools to our LangGraph agent, if the current API supports a client-operated backend. Same metrics.
7. Comparison: the same 10 scripted test calls through A, B (and C) → cart match, p50/p95 voice-to-voice latency, interruptions handled, cost per call.

## Out of scope

Phone/SIP (P15).

## Definition of done

- [ ] Pipeline B places an order end to end with every tool executed on the server.
- [ ] Test: the browser's ephemeral secret cannot cause an order to be placed without the server gate.
- [ ] The server API key never reaches the browser (test on the session endpoint's response and bundle scan).
- [ ] Comparison table saved under `evals/results/voice/` and drafted in the README.

## Failure mode guarded against

Putting the API key or tool authority in the browser, or pipeline B bypassing the read-back gate.

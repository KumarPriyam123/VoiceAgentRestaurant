# P06 — Voice pipeline A: cascaded over WebSockets

**Goal:** a guest places a full Hinglish order by voice from the browser, with interruptions handled and every stage's latency measured.

**Read first:** CLAUDE.md (I7, hazards on browser audio and barge-in); P02 results; P05 internal turn API; docs of the chosen STT and TTS engines.

## Build

1. Browser `/call?table=<n>` in `apps/web`: recording notice before the mic opens; `getUserMedia` with echoCancellation, noiseSuppression, autoGainControl; AudioWorklet capture → resample to the STT's rate (PCM16, 20 ms frames) → WebSocket binary frames; AudioWorklet playback with a bounded jitter buffer; live captions; cart panel updated from events; mute and end-call.
2. WebSocket protocol documented in `docs/voice-protocol.md`: client→server audio + control JSON; server→client audio, partial/final transcripts, `cart_updated`, `agent_state`, latency marks.
3. Voice activity detection (Silero) and endpointing with tunable silence and minimum-speech thresholds.
4. STT: the P02 default behind the engine interface; streaming partials where the engine supports them.
5. Agent turn via P05's internal API with streamed text → sentence chunker → TTS. Compare OpenAI TTS and Sarvam TTS for Hinglish naturalness on 20 sample replies; record the choice. First audio goes out as soon as the first sentence is ready.
6. Barge-in: when speech starts during playback, stop playback in the client, cancel LLM and TTS on the server, and cut the assistant's last message in agent state to the text actually played (track played audio duration → text offset).
7. Latency marks per turn: end of speech, STT final, LLM first token, TTS first audio, first audio played (reported back by the client). Stored on the call.
8. Recording per call (consent played), stored in `data/recordings` in dev; retention job deletes after `RETENTION_DAYS`.
9. Limits: max call length 8 min, bounded frame queues, idle timeout.

## Out of scope

Realtime / WebRTC (P07), fine-tuned model (P08), phone lines (P15).

## Definition of done

- [ ] A full Hinglish order by voice on localhost, from greeting to placed order, recorded on video.
- [ ] p50 / p95 per stage for 10 scripted live test calls, stored and shown in the call log.
- [ ] Automated barge-in test (inject speech during playback): playback stops and the assistant message is truncated to the played text.
- [ ] Load test: 5 concurrent sessions with event-loop lag measured and under a threshold you set and record.
- [ ] Recording notice plays before any audio is stored (test).

## Failure mode guarded against

Barge-in leaving the agent believing the guest heard everything; sync STT/TTS blocking the event loop; unbounded buffers adding seconds of latency.

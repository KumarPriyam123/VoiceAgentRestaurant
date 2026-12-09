# Voice protocol (pipeline A)

One WebSocket per call between the browser (`apps/web` `/call`) and `services/voice`.

```
ws://<voice>/ws/call?table=<1..999>     dine-in at a table
ws://<voice>/ws/call                    takeaway
```

The `Origin` header must be one of `VOICE_ALLOWED_ORIGINS`, or the handshake is refused (HTTP 403). When the service has no speech engines configured or already has `VOICE_MAX_SESSIONS` calls open, it accepts the connection and closes it at once with code **1013** (try again later).

## Audio

| Direction | Format |
|---|---|
| browser → server | binary frames: 16 kHz, mono, PCM16 little-endian. 20 ms (640 bytes) per frame is normal; at most 160 ms (5120 bytes) per frame. Odd lengths or larger frames get an `error` `BAD_AUDIO_FRAME`. |
| server → browser | one JSON `audio` header, then exactly one binary frame with that segment's PCM (same format). A segment is one sentence. |

The browser captures with `echoCancellation`, `noiseSuppression` and `autoGainControl` on, and resamples to 16 kHz in an AudioWorklet before sending.

The server queues at most 64 inbound frames (about 1.3 s); when the queue is full the oldest frame is dropped. Nothing is buffered without a bound.

## Consent (I7)

1. The server sends `session`, then the recording notice as audio segment **0** (`kind: "notice"`).
2. Until the browser reports `playback` `done` for segment 0, the server **drops** every audio frame. Nothing is run through VAD, sent to STT, recorded or stored.
3. `done` for segment 0 is the guest's consent. Core stores it, recording starts, and the server sends `consent` and then the greeting.
4. If segment 0 is reported `stopped` before 90 % of it played, the call ends (`hangup`) with nothing stored.

The browser keeps the microphone closed until it has played the notice.

## Browser → server (JSON text frames, at most 2 KB)

| `type` | Fields | Meaning |
|---|---|---|
| `playback` | `seq`, `state` (`started` \| `done` \| `stopped`), `played_ms` | Progress of an audio segment. `started` when its first sample plays; `done` when it played to the end; `stopped` with the milliseconds actually played when playback was cut (barge-in or mute). |
| `mute` | `muted` | While muted, frames are dropped and the endpointer resets. |
| `end` | — | The guest hangs up. |

## Server → browser (JSON text frames)

| `type` | Fields | Meaning |
|---|---|---|
| `session` | `call_id`, `sample_rate`, `frame_ms`, `max_call_s` | First message. |
| `agent_state` | `state`: `notice` \| `listening` \| `thinking` \| `speaking` | For the UI. |
| `audio` | `seq`, `turn`, `kind` (`notice` \| `reply`), `text`, `duration_ms`, `bytes` | Header of the binary frame that follows. `text` is the caption. |
| `consent` | `recording: true` | The notice played; the call is recorded from here. |
| `speech` | `state`: `started` \| `ended` | The endpointer heard the guest start or stop. |
| `transcript` | `role: "guest"`, `turn`, `text` | Final transcript of the guest's turn. The STT engines are batch APIs, so there are no partial transcripts. |
| `stop_audio` | `turn` | Barge-in: stop every segment of this turn, including any that arrive later, and report each as `stopped` with `played_ms`. |
| `readback` | `cart_version`, `total_paise` | The agent read the order back. |
| `order_placed` | `order_number`, `total_paise` | The order is placed. |
| `handoff` | `reason` | Staff were asked to take over. |
| `cart_updated` | `cart`, `stage` | After each turn: `cart` is `{id, version, lines[], total_paise}` or `null`. |
| `marks` | `turn`, `marks`, `truncated`, `heard` | The turn is over: latency marks (below), whether the guest cut the reply short, and the reply text the guest heard. |
| `error` | `code` | `BAD_AUDIO_FRAME`, `BAD_MESSAGE`, `CALL_FAILED`. |
| `ended` | `reason`, `outcome` | Last message. `reason`: `guest`, `hangup`, `idle`, `max_length`, `error`, `server`. `outcome`: `placed`, `no_order`, `handoff`, `hangup`, `error`, `timeout`. |

## Barge-in

When the guest starts speaking while a reply is still being made or played:

1. The server sends `stop_audio` and cancels the reply's agent stream and TTS.
2. The browser stops playback and reports `stopped` with `played_ms` for each open segment. It has 1 s; a segment with no report counts as unplayed.
3. The server works out the heard text: every segment played to the end, plus the share of the cut segment's words matching the share of its audio played, rounded down to whole words.
4. The agent's last assistant message is cut to that text (`POST /internal/threads/{id}/heard`). An order read-back that was not heard to the end is marked unheard, so a following "yes" gets the read-back again instead of placing the order (I3).
5. If the agent cannot be told after a retry, the call ends: going on would let the agent believe the guest heard text they did not hear.

A sentence that TTS failed to speak counts as not heard in the same way.

## Latency marks

Milliseconds since the call started, on the server's clock, per guest turn:

| Mark | When |
|---|---|
| `speech_end` | The guest stopped speaking: the endpoint time minus the `VAD_SILENCE_MS` of silence that ended the turn. |
| `stt_final` | The final transcript returned. |
| `llm_first_text` | The agent's first sentence arrived. |
| `tts_first_audio` | The first sentence's audio was ready. |
| `first_audio_played` | The browser's `started` report for the turn's first segment arrived (includes the network hop back). |

Core stores them per call (`POST /calls/{id}/marks`) and the call log (`GET /calls`) shows p50 and p95 per stage, each measured from `speech_end`. `stt_ms` therefore includes the endpointing silence.

## Limits

| Limit | Default | Setting |
|---|---|---|
| Call length | 8 min | `CALL_MAX_SECONDS` |
| No speech or playback while listening | 60 s | `CALL_IDLE_SECONDS` |
| Notice not played | 60 s | fixed |
| Open calls per process | 20 | `VOICE_MAX_SESSIONS` |
| Inbound frame queue | 64 frames | fixed |
| Utterances waiting for a turn | 4 (oldest dropped) | fixed |

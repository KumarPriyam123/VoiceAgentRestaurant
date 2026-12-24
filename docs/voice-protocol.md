# Voice protocol

Pipeline A first; [pipeline B](#pipeline-b-realtime-model-over-webrtc) uses the same socket messages for everything but the guest's and the model's audio.

One WebSocket per call between the browser (`apps/web` `/call`) and `services/voice`.

```
ws://<voice>/ws/call?table=<1..999>     dine-in at a table
ws://<voice>/ws/call                    takeaway
```

The page takes `/call?table=3`, plus `pipeline=b` for pipeline B and `script=<id>` for a call made from a written test script (`evals/voice/scripts.yaml`); the script id is stored with the call. The page adds `traceparent=<W3C trace context>` when tracing is on (P12): a browser cannot set headers on a WebSocket.

The `Origin` header must be one of `VOICE_ALLOWED_ORIGINS`, or the handshake is refused (HTTP 403). When the service has no speech engines configured or already has `VOICE_MAX_SESSIONS` calls open, it accepts the connection and closes it at once with code **1013** (try again later).

While the demo is public (`DEMO_MODE=true`, P14) a call needs a pass: `pass=<token>`. The page gets it from the gateway (`POST /guest/passes` with the invite code and the bot check's token). It works once, within two minutes, and is used only after the checks above. Without a good pass the connection is accepted and closed at once with code **4403**; if core cannot be asked, with 1013. Calls then last 3 minutes at most.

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
| `contact` | `phone`, `whatsapp_consent` | The number typed on the page, for order messages on WhatsApp. Answered by `contact_saved`, or by an `error` (`CONSENT_REQUIRED`, `INVALID_PHONE`). |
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
| `order_placed` | `order_number` (text, like `CC-261206-007`), `total_paise` | The order is placed. |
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

## By phone

`/ws/phone` is for a telephony provider, not for a browser: HTTP Basic instead of an `Origin`, and the provider's own JSON messages with base64 audio. `PhoneSocket` turns them into the messages on this page, so consent, interruptions, recording and limits are the same. Which message becomes which, and how to connect a number: [phone.md](phone.md).

| Closed with | Meaning |
|---|---|
| HTTP 403 | Wrong or missing secrets, or the line is not configured |
| 1003 | Sound in a format the service does not take |
| 1013 | Busy, not ready, or the demo's budget is used up |

## Pipeline B: realtime model over WebRTC

```
ws://<voice>/ws/realtime?table=<1..999>&script=<id>     both optional
```

The guest's voice and the model's voice travel over WebRTC between the browser and OpenAI. Everything else stays on this WebSocket, and the voice service controls the model over a connection of its own (the sideband). The browser gets no OpenAI credential.

1. Notice and consent work as in pipeline A: segment 0 plays from this socket, then the server sends `consent` with `recording: false`. Pipeline B stores transcripts, no audio.
2. The browser opens the microphone, adds its track to an `RTCPeerConnection` (no data channel) and sends `offer`. An offer before consent is refused with `CONSENT_REQUIRED`.
3. The server creates the call with OpenAI (`POST /v1/realtime/calls`, the server's key), attaches the sideband, and sends `answer`.
4. When the peer connection is up, the browser sends `connected`. From the offer to this point there are 20 s.
5. The read-back is spoken by our own text-to-speech and arrives on this socket as an `audio` segment of `kind: "readback"`. The model is held silent until the guest's reply has been judged. Only a clear yes in a turn that began after the read-back had played to its end places the order.

| Message | Direction | Fields | Meaning |
|---|---|---|---|
| `offer` | browser → server | `sdp` (at most 32,000 characters) | The WebRTC offer, once. |
| `connected` | browser → server | none | Media flows; the model may greet the guest. |
| `answer` | server → browser | `sdp` | The WebRTC answer. |
| `caption` | server → browser | `id`, `turn`, `text` | What the model said in one response part. |

Differences from pipeline A: binary frames from the browser are refused; `transcript` can arrive after the reply it caused, so the page puts it above that reply; `marks.heard` is empty; `stop_audio` covers only our own segments, because OpenAI stops the model's audio itself when the guest speaks; mute disables the microphone track in the browser. `tts_first_audio` is when the model's audio starts going out, and `first_audio_played` exists only for turns answered by one of our own segments. More error codes: `CONSENT_REQUIRED`, `ALREADY_CONNECTED`.

If the model's session is changed by anyone else (instructions or tools), or the sideband is lost, the server ends the call.

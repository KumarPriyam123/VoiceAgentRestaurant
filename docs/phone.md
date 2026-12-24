# Ordering by phone (P15)

A guest calls a number, hears the same recording notice, orders with the same agent and gets the same read-back as on the page. A telephony provider answers the call and streams its sound to `services/voice` over a WebSocket.

**State:** built and tested against a fake provider that follows Exotel's published protocol (`services/voice/tests/exotel_testkit.py`, `scripts/e2e.sh --phone`). **No real call has been made.** That needs a number, and a number needs an account whose holder has been verified.

## How it works

```
caller ── phone network ── Exotel ══ WebSocket, 8 kHz ══▶ /ws/phone ─▶ PhoneSocket ─▶ the same call session as /ws/call
```

`PhoneSocket` (`services/voice/src/orderbol_voice/phone.py`) translates between the provider's messages and those of [the voice protocol](voice-protocol.md). Everything after it is pipeline A, unchanged.

| On the page | By phone |
|---|---|
| Browser reports what it has played | The provider sends back a `mark` when the sound before it has been played; there is one after the first 20 ms and then every 100 ms |
| `stop_audio` when the guest interrupts | `clear`, and nothing is sent after it for that reply |
| Whole sentences are sent at once | At most 1 s ahead of what has been played, because the provider drops sound it cannot hold |
| 16 kHz | 8 kHz up and down, PCM or mu-law |
| Table or takeaway | Always takeaway |
| Guest types a WhatsApp number and ticks a box | After the order the agent asks whether it may write to the number that is calling, naming its last four digits |

Rules that hold for a phone call as for any other:

- **Recording notice first (I7).** Nothing said during the notice is kept or sent to a speech engine. Who hangs up before its end leaves neither sound nor text.
- **The caller's number** is held in memory during the call. It is stored, encrypted, only after a clear yes to a question that was heard to its end. It is in no log, no trace and not in the agent's stored conversation. A second call never knows who called before.
- **Spending limits (P14).** While `DEMO_MODE=true`, phone calls use up the daily calls and the budget of one invite code (`PHONE_INVITE_CODE`). Without it they are refused. A silent line ends after 30 s.

## Setting it up with Exotel

1. Open an Exotel account and complete its verification (see "Rules" below). Buy or rent a number. The flow needs the **Voicebot** applet, which streams in both directions; the Stream applet only listens. If the account does not show it, ask Exotel's support.
2. Put the service where Exotel can reach it: the AWS stack ([aws.md](aws.md)) or a stable HTTPS tunnel to port 8004.
3. Set two random values and restart the voice service. They must be made of letters and digits only, because they become part of an address:

   ```bash
   openssl rand -hex 24     # once for PHONE_STREAM_KEY, once for PHONE_STREAM_TOKEN
   ```

   On AWS: `scripts/aws-secrets.sh`, then the `deploy` workflow.
4. If the stack is public, sign in as the owner, create an invite named "phone" with the number of calls a day you want to pay for, and set `PHONE_INVITE_CODE` to its code.
5. In Exotel's App Bazaar make a flow: incoming call → **Voicebot** → Hangup. The applet's address:

   ```
   wss://<PHONE_STREAM_KEY>:<PHONE_STREAM_TOKEN>@<host>/ws/phone
   ```

   Leave **Record** off: this service records after the notice, and a second recording at the provider would have no notice and no deletion after 30 days. Leave the sample rate at 8000; 16000 works too.
6. Attach the flow to the number and call it.

If the call ends at once, look at the voice service's log:

| Log line | Meaning |
|---|---|
| nothing, and HTTP 403 at the provider | The two secrets in the address and in `.env` are not the same, or one is empty |
| `phone line not understood` | The sound is in a format this service does not take; `problem` says which |
| `phone call refused`, `busy` / `not ready` | `VOICE_MAX_SESSIONS` calls are open / no speech engines are configured |
| `phone call refused: no demo pass` | The invite's calls or the day's budget are used up |

## What to check on the first real call

- **The format of the sound.** Exotel's [applet page](https://developer.exotel.com/docs/agentstream/stream-voicebot-applet) says 16-bit PCM; its [extension guide](https://developer.exotel.com/docs/agentstream/stream-voicebot-extension) says mu-law by default. The stream itself does not say which it is, so the service tells them apart by the size of a frame (320 or 160 bytes at 8 kHz) and refuses anything else. One call shows which page is right.
- **Whether marks come back on time.** Interruptions cut the agent's memory to what the marks say was heard.
- **Echo.** A phone on loudspeaker may send the agent's own voice back and interrupt it. The browser removes echo; here only the phone and the network do. If it happens, raise `VAD_THRESHOLD`.
- **Latency.** `GET /calls?line=phone` on core gives p50 and p95 per stage for phone calls; compare with `line=browser`. In the owner's call log, "Phone only" shows the marks of each call; the dashboard's p50 and p95 mix both lines.

## How much the phone costs in recognition

```bash
scripts/eval.sh asr --phone
```

scores the test clips after they have been through the sound of a phone call: 300 to 3400 Hz, 8 kHz, mu-law and back to 16 kHz by the same code a live call uses. The result says so in its file, never replaces an engine's ordinary result, and gets its own browser/phone table in the README. It cannot show what a real network adds: dropouts, compression by mobile codecs, traffic noise.

**It has not been run.** There are no real recordings yet, and the synthetic clips wait for the question about Sarvam's terms (top of [HANDOFF](HANDOFF.md)).

## Rules

What is known, and from where. This is not legal advice; ask the provider before going live.

- In June 2025 the Department of Telecommunications told licensed operators to verify the identity of internet telephony customers, business connections included: [circular of 16 June 2025](https://eservices.dot.gov.in/sites/default/files/circular-notifications/s.no-15-16.6.2025.pdf), [summary by a law firm](https://www.mondaq.com/india/telecoms-mobile-cable-communications/1659908/changes-to-kyc-requirements-for-internet-telephony-services). Read on 2026-12-24. The number has to come from a licensed provider that does this verification; a home-made bridge from a SIM card to the internet is not an option.
- **Not found:** a public list of the documents Exotel asks for, and a rule written specifically for a machine that answers calls. Ask Exotel both, in writing.
- The service only answers. It never calls anyone (I12), so the rules for marketing calls do not come into play.
- The notice at the start says that the call is recorded and for how long it is kept.

## Why not pipeline B over SIP

OpenAI's realtime API can [take calls over SIP](https://developers.openai.com/api/docs/guides/realtime-sip) directly. It would need a SIP trunk instead of a flow, sends the caller's sound abroad before our notice has played, and leaves no recording of our own. Pipeline A keeps the notice, the limits and the choice of speech engine on our side, and one media-stream adapter was all it took.

# P15 — Phone line (stretch)

**Goal:** guests call a real Indian phone number and order exactly as they do in the browser.

**Read first:** CLAUDE.md (I7, I8); current docs and KYC rules of an Indian telephony provider (e.g. Exotel) for numbers that connect to internet voice; OpenAI's SIP docs.

## Build

1. Choose a provider after checking KYC and Indian rules for numbers that bridge to internet voice. Record the decision.
2. Route inbound calls either to the realtime API over SIP (pipeline B) or as a media stream over WebSocket into pipeline A (8 kHz μ-law → resample).
3. The same recording notice plays first; caller id (hashed) can be used for the WhatsApp confirmation after spoken consent.
4. Run P02's ASR eval on 8 kHz versions of the test set and report the drop.

## Definition of done

- [ ] Call the real number, place an order, receive the WhatsApp confirmation. _Not done: needs a number from a verified account. The same path is checked by `scripts/e2e.sh --phone` against a fake provider that follows Exotel's published protocol._
- [ ] Latency and dish-name error rate table: phone vs browser. _Not done: the tools are there (`GET /calls?line=phone`, `scripts/eval.sh asr --phone`) and tested, but there has been no real call and no evaluation run._

## Failure mode guarded against

Breaking Indian telecom rules, or 8 kHz phone audio silently wrecking recognition accuracy.

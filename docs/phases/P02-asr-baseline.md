# P02 — Speech-recognition baseline (measure first)

**Goal:** know which speech-to-text engine actually hears Hinglish dish names before any voice code is written.

**Read first:** CLAUDE.md (I7, I11); the seed menu from P01.

## Build

1. Test set in `evals/asr/`:
    - `real/`: scripted order utterances read by consenting speakers. Target 150+ utterances from 5+ speakers, 16 kHz mono WAV. Scripts are generated from the seed menu with templates ("do {qty} {item} aur ek {item2}, {spice} rakhna").
    - `synthetic/`: TTS-generated utterances in several voices, always reported separately.
    - `manifest.csv`: path, speaker_id, source (real/synthetic), reference text (Roman and Devanagari), expected dish ids.
    - Audio and consent records live in `data/` (gitignored) or a private Kaggle dataset; git holds only manifests.
2. A recording helper (`scripts/record.sh` → small Python tool) that shows each prompt and records it.
3. Normaliser: transliterate hypothesis and reference to one Roman form, lowercase, strip punctuation, normalise numbers. Choice of script must never count as an error.
4. Metrics: WER, CER, and **dish-name error rate** (expected dishes not matched after alias matching against the menu; record the fuzzy-match threshold).
5. Engines behind one interface, each timed (time to final transcript):
    - faster-whisper: small and large-v3-turbo, local
    - OpenAI's current transcription model (check docs)
    - Sarvam's current speech-to-text model in code-mixed and transliterated output modes (check docs)
6. `scripts/eval.sh asr` → results JSON + a markdown table: engine, WER, CER, dish-name error rate, p50/p95 latency, cost per minute (prices from a dated config table).

## Out of scope

Fine-tuning (P08), streaming integration (P06).

## Decisions

- **ASK:** which engine becomes pipeline A's default, after Kumar sees the table.

## Definition of done

- [ ] 150+ real utterances from 5+ speakers; consent recorded for each speaker.
- [ ] Table with at least 4 engine configurations, real and synthetic reported separately.
- [x] Normaliser unit tests: the same sentence in Devanagari and Roman scores 0 errors. _`evals/tests/asr/test_normaliser.py`, over every prompt._
- [x] Dish-name error rate unit-tested on hand-made cases (alias hit, misspelling, missing dish). _`evals/tests/asr/test_dishes.py`._
- [ ] The test speakers are listed in `evals/asr/TEST_SPEAKERS.txt` so P08 can exclude them.

## Failure mode guarded against

Building the whole voice stack on an engine that can't hear "dal makhani", or picking the wrong engine because script differences were counted as errors.

## Hazards

Raw voice recordings are personal data: never commit them, and delete on request.

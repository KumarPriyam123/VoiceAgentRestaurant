# HANDOFF

## Current state

**P02 — Speech-recognition baseline: tooling built and tested; synthetic set measured on 10 engine configurations, real recordings not made yet.** The first part (`phase/p02-asr-baseline`) is merged into `main` through pull request #1; the rest (port fix, local Whisper results, resumable runs) is on `phase/p02-asr-finish`. Everything that can be checked without recordings or API keys is done and green. The faster-whisper weights are downloaded (2.0 GB in `data/asr/models`, pinned commits) and both models load and transcribe on this laptop. The real-recordings table still needs speakers from Kumar (see Next). P01 is merged into `main` (`9449aea`). Remote: https://github.com/KumarPriyam123/VoiceAgentRestaurant (**public**); `main` and all phase branches pushed 2026-12-08. First CI run on `main` passed (lint, tests, 6 Docker builds: https://github.com/KumarPriyam123/VoiceAgentRestaurant/actions/runs/48038651141). CI runs on pushes to `main` and on pull requests only, so the P02 branch has not been through CI yet.

P00 foundation and P01 order engine are unchanged (schema, seed of 77 dishes, pricing, confirmation tokens, cart/order engine with outbox, internal API; see `docs/DECISIONS.md`).

P02 adds, all in `evals/` (package `orderbol-evals`, CLI `orderbol-eval`):

- **Dataset files** (`evals/asr/`, git): `prompts.csv` (200 prompts generated from the seed menu by `templates.yaml` + `spoken_forms.yaml`; the first 150 cover all 77 dishes), `manifest.csv` (600 synthetic clips; no real recordings yet), `lexicon.yaml` + generated `lexicon_classes.txt`, `engines.yaml` (12 configurations), `prices.yaml` (dated, with per-request minimums), `synthetic.yaml`, `CONSENT.md` (v2: names all five services), `TEST_SPEAKERS.txt` (no speakers yet). Audio, consent records and model weights go to `ASR_DATA_DIR` (`data/asr`, gitignored).
- **Normaliser** (`asr/translit.py`, `asr/text.py`, `asr/vocab.py`): Devanagari→Roman, spelling folds, number words, menu-derived spelling classes.
- **Metrics** (`asr/metrics.py`, `asr/dishes.py`): corpus WER/CER (jiwer), dish-name error rate (rapidfuzz alias matching, threshold 85), nearest-rank p50/p95.
- **Engines** (`asr/engines/`): faster-whisper small and large-v3-turbo (local CPU), OpenAI `gpt-transcribe` with and without menu keyword hints, Sarvam `saaras:v4` codemix and translit, ElevenLabs Scribe v3 with and without menu keyterms, Deepgram Nova-3 (`multi` with and without menu keyterms, monolingual `hi`; every request opts out of training), Whisper large-v3 on Groq (paced to 18 requests/min outside the latency clock); a fake engine for tests.
- **Runner + report** (`asr/runner.py`, `asr/report.py`): `evals/results/asr/<UTC stamp>.json` + `.md` (real and synthetic in separate tables), raw per-clip lines in `evals/results/raw/asr/` (gitignored). API latency is the round trip of the request that succeeded; provider retries are counted in a Retries column, never folded into latency.
- **Recording helper** (`asr/record.py`, `asr/speakers.py`): consent step, 16 kHz capture with level warnings, keep/re-record/play/skip/quit, delete-speaker with tombstone.
- **Synthetic set** (`asr/tts.py`): Sarvam `bulbul:v4-flash`, 100 prompts × 6 voices, resumable.
- **Scripts**: `scripts/eval.sh asr`, `scripts/asr.sh <models|synth|check|prompts|lexicon|delete>`, `scripts/record.sh`. Paid steps print a ₹ estimate and ask first.

Definition of done (phase file), honestly:

| DoD item | Status | Evidence |
|---|---|---|
| 150+ real utterances from 5+ speakers; consent recorded for each | **Not done** | Needs speakers; the helper and consent flow are tested with a fake microphone only (`test_speakers_record.py`) |
| Table with ≥ 4 engine configurations, real and synthetic separate | **Half done** | Synthetic table has 10 configurations (Synthetic results below); report separation tested with fake engines (`test_runner.py`); no real-recordings table yet, and the two OpenAI configs need a key |
| Normaliser: same sentence in Devanagari and Roman scores 0 errors | Done | `test_normaliser.py::test_same_sentence_in_devanagari_and_roman_scores_zero_errors`, and all 200 prompts (`::test_every_prompt_scores_zero_errors_across_scripts`) |
| Dish-name error rate unit-tested on hand-made cases (alias, misspelling, missing) | Done | `test_dishes.py` |
| Test speakers listed in `evals/asr/TEST_SPEAKERS.txt` | File exists, empty | `record.sh` adds each speaker on their first kept clip |

Failure mode guarded against ("script differences counted as errors"): `test_every_prompt_scores_zero_errors_across_scripts`; "an engine that can't hear dal makhani" is guarded only once the real table exists.

Verified by hand: both faster-whisper models load from the pinned weights and transcribe a clip from Windows' offline TTS ("One butter chicken, two garlic naan and one dal makhani, please."); small in `hi` mode returned Devanagari, large-v3-turbo returned Roman with digits and, in `hi` mode, `dalmachani` for dal makhani. `test_local_models.py` keeps the real-weights path tested on this machine.

Verified live (2026-12-08, `scripts/asr.sh live -k sarvam`): Sarvam TTS made a clip of "एक मसाला चाय और दो समोसे" and Sarvam STT (`saaras:v4`, codemix) heard "1 मसाला चाय और 2 समोसे।".

Verified live (2026-12-08): Groq `whisper-large-v3` heard the same clip word for word ("एक मसाला चाय और दो समोसे।"). ElevenLabs `scribe_v3` with all 77 menu keyterms (sent as repeated form fields) heard "1 मसाला चाय और 2 समोसे।"; its API key needs Speech to Text permission (a key without it gets HTTP 401 `missing the permission speech_to_text`).

Verified live (2026-12-08): Deepgram `nova-3` `multi` with `hi,en` hints and 62 menu-word keyterms heard "एक मसाला चाय और दो समोसे." The first attempt sent all 77 dish names and got HTTP 400 (500-token keyterm cap); see RETRO and DECISIONS for the switch to distinct menu words and the token estimate.

Not verified: microphone capture on real hardware, live calls to OpenAI (no key), anything on real recordings (accuracy and latency). For the three newest providers the request shapes come from their docs and are tested against faked transports only; the least certain parts (ElevenLabs `keyterms` as repeated form fields, Deepgram keyterms with `multi`) are what the live tests exercise first.

### Synthetic results (2026-12-08): synthetic audio only, never enough alone to pick an engine

600 clips: 100 prompts read by 6 Sarvam `bulbul:v4-flash` voices, 28.7 min. Results files `evals/results/asr/20261208T164906Z.*` (API engines) and `20261208T182003Z.*` (Groq re-run after the latency fix; the first file's Groq latency is wrong, see RETRO), `20261208T230414Z.*` (fw-small), `20261209T222342Z.*` (fw-large-v3-turbo). WER and dish errors are per corpus; latency is one request at a time from this laptop.

| Engine | WER | CER | Dish-name error | p50 | p95 |
|---|---:|---:|---:|---:|---:|
| elevenlabs-scribe-v3-menu-hints | 0.3% | 0.1% | 0.1% (1/858) | 740 ms | 1,066 ms |
| sarvam-saaras-v4-translit | 0.4% | 0.3% | 0.5% (4/858) | 278 ms | 396 ms |
| sarvam-saaras-v4-codemix | 0.6% | 0.2% | 0.5% (4/858) | 277 ms | 387 ms |
| elevenlabs-scribe-v3 | 0.6% | 0.3% | 1.5% (13/858) | 694 ms | 1,036 ms |
| deepgram-nova3-hi | 2.8% | 1.3% | 1.2% (10/858) | 553 ms | 761 ms |
| groq-whisper-large-v3 | 6.8% | 1.8% | 2.7% (23/858) | 489 ms | 696 ms |
| deepgram-nova3-multi-menu-hints | 9.2% | 7.8% | 11.3% (97/858) | 839 ms | 1,466 ms |
| fw-large-v3-turbo (local CPU, int8) | 9.2% | 2.9% | 5.8% (50/858) | 15,223 ms | 26,490 ms |
| deepgram-nova3-multi | 9.6% | 8.3% | 11.0% (94/858) | 628 ms | 992 ms |
| fw-small (local CPU, int8) | 27.5% | 9.4% | 14.8% (127/858) | 4,865 ms | 9,925 ms |

No engine failed a clip. The first API run predates the Retries column: Groq took over 2 s on 525 of 600 calls (retries, hence the re-run); every other engine on at most 3, too few to move p50 or p95. The local models run on this laptop's CPU (int8, beam 5) alongside other work, so their latency is a rough figure. fw-large-v3-turbo was lost three times to restarts mid-run before the runner could resume (see RETRO); its row is one uninterrupted run on committed code.

Read with care:

- **Sarvam voiced the clips and Sarvam transcribes them best.** Same vendor at both ends may favour it; only the real-recordings table can settle that.
- **Deepgram `multi` drops the opening word or two on 66 of 600 clips** (e.g. "मैंगो लस्सी के साथ…" heard as "लस्सी के साथ…"); `hi` mode never does on the same audio. The synthetic clips start speech ~20 ms in. Re-sending 12 of the clipped clips with 500 ms of leading silence fixed all 12 (one-off probe, not in the results). Its keyterms cannot help a word it never transcribes, which is why the hint config is no better.
- **Menu hints help ElevenLabs**: dish misses 13 → 1.
- **fw-small is far behind every API engine** on the same clips (WER 27.5%, 127 of 858 dish names missed) and takes ~5 s per clip on this CPU.
- **fw-large-v3-turbo is far better than fw-small but behind Groq's hosted Whisper large-v3** (WER 9.2% vs 6.8%, 50 vs 23 of 858 dish names missed), and takes 15 s (p50) for clips that average 2.9 s, about 5x slower than real time on this laptop's CPU: not usable for a live call without a GPU.
- **Groq Whisper** mostly misspells English-origin dish words in Devanagari ("अमरिच्छरी फिश", "mix weight").

## How to run

```bash
scripts/dev.sh            # creates/extends .env, starts infra, migrates + seeds, starts services
DEV_DETACH=1 scripts/dev.sh   # same, but return instead of following logs
scripts/dev.sh stop       # stop services;  scripts/dev.sh down  also stops infra
scripts/test.sh           # compose Postgres + pytest (REQUIRE_PG=1) + vitest; ~2.5 min
scripts/lint.sh           # ruff, mypy strict, eslint, tsc, CRLF, exec bit, gitleaks
scripts/db-reset.sh       # drop + recreate local DB, migrate, seed; refuses non-loopback hosts
uv run python -m orderbol_core.seed            # re-apply the seed (DATABASE_URL)
uv run alembic -c services/core/alembic.ini upgrade head
```

Inside the core image: `alembic -c /app/core/alembic.ini upgrade head` and `python -m orderbol_core.seed --file /app/core/seed/chulha.yaml`.

Try the API: core's Swagger UI at `http://127.0.0.1:8001/docs`; every route needs `Authorization: Bearer <INTERNAL_TOKEN_...>` from `.env`.

P02 (speech recognition):

```bash
scripts/asr.sh check                 # manifest, prompts, consent and audio consistent?
scripts/asr.sh models                # download pinned faster-whisper weights (~2.1 GB, asks first)
scripts/record.sh --list-devices
scripts/record.sh --speaker S01      # consent on first use, then ~30 prompts; Enter/s/q
scripts/asr.sh synth                 # synthetic set via Sarvam TTS (paid, asks first, resumable)
scripts/eval.sh asr                  # all engines, real + synthetic; asks before paid engines
scripts/eval.sh asr --engine fw-small --source real --limit 10   # cheap smoke run
scripts/asr.sh delete --speaker S01  # withdrawal: delete all of S01's data (asks first)
scripts/asr.sh live                  # paid smoke tests for every key in .env, a few paise each (asks first)
scripts/asr.sh live --yes -k groq    # one provider; prints what the engine heard
```

An interrupted `scripts/eval.sh asr` run (crash, reboot) resumes when the same command is run again: each clip's result is saved under `evals/results/raw/asr/checkpoints/` (gitignored) as soon as it is scored, and the file is deleted once the results are written. `--fresh` starts over.

## Hazards in play

- **Use `127.0.0.1`, not `localhost`, for local DSNs and service URLs** on Windows: `localhost` tries `::1` first and costs ~2 s per new connection. `.env.example` now uses `127.0.0.1`; an older `.env` may still say `localhost` (edit it by hand: `ensure_env` never rewrites existing values).
- **Confirmation key rotation**: add `k2:<secret>` to `CONFIRM_TOKEN_KEYS`, set `CONFIRM_TOKEN_ACTIVE_KID=k2`, restart core, and remove `k1` only after `CONFIRM_TOKEN_TTL_SECONDS` has passed. Secrets must be ≥ 32 bytes; core refuses to start otherwise.
- **Re-seeding** keeps staff-set availability, updates prices, deletes options removed from the YAML and marks removed items unavailable. A cart line whose option was deleted makes that cart return 409 `OPTIONS_CHANGED` until the line is removed.
- **Host ports stay below 49152** (Windows' dynamic range): WinNAT/Hyper-V reserves port blocks inside it at boot, and Docker then silently fails to publish a port in a reserved block (Postgres on 55432 vanished after a reboot on 2026-12-09). Postgres is on 45432, Redis on 46379; port 5678 is held by another project's n8n container (`infra-n8n-1`), so this machine's `.env` uses `N8N_HOST_PORT=45678`. If a published port vanishes, check `netsh int ipv4 show excludedportrange protocol=tcp` first. An older `.env` still on 55432/56379 needs its port lines edited by hand, then `docker compose -f infra/docker-compose.yml --env-file .env up -d --force-recreate postgres redis n8n`.
- **CRLF from Python on Windows**: `Path.write_text()` writes CRLF; use `write_bytes` or `newline="\n"`. Edit shell scripts directly, never via escaped Python strings.
- **FastAPI + `from __future__ import annotations`**: route modules (`main.py`, `api/routes.py`) must not use the future import.
- **Postgres init scripts run once**; a broken init needs `down -v` (destroys local data).
- **Windows console encoding**: printing `₹` or Devanagari from Python needs `PYTHONIOENCODING=utf-8`.
- Real environment variables win over `.env`; `test.sh` forces `REQUIRE_PG=1`. The test fixtures refuse a test database whose name does not end in `_test`.
- pnpm 11 `allowBuilds`; `next dev` writes a gitignored `apps/web/AGENTS.md`; `npm` fails at the repo root (`EBADDEVENGINES`).
- **Raw voice recordings and consent records are personal data.** They live only in `data/asr/` (gitignored). Never copy them into the repo, a gist or a public dataset. A withdrawal is `scripts/asr.sh delete --speaker <id>`; then commit the manifest/`TEST_SPEAKERS.txt` change and re-run the eval (old results files still include the speaker in their averages).
- **Paid APIs**: OpenAI, Sarvam, ElevenLabs, Deepgram and Groq keys go in `.env` (never printed; check presence only). Every paid command asks first; `--yes` skips the question, so use it only when the estimate is known. Engines without a key are skipped only if you leave them out with `--engine`.
- **Provider data use (consent v2 depends on these)**: ElevenLabs trains on audio unless "Improve the models for everyone" is off in the account (profile picture, top right > Terms and privacy > Data use; not under Settings > Profile); real clips are refused until `ELEVENLABS_TRAINING_OPT_OUT=true`. Kumar switched it off on 2026-12-08 and set the flag. The opt-out covers only audio sent afterwards; if the account or key ever changes, check the toggle again. Deepgram keeps audio for training unless `mip_opt_out=true` (set in code on every request; never remove it). Groq keeps nothing by default but may log up to 30 days for faults or abuse; turn on Zero Data Retention in its Data Controls if you can. Changing any of this, or adding a provider, needs a new `CONSENT.md` version, and speakers on the older version must consent again.
- **Deepgram keyterm cap**: 500 tokens per request (tokenizer unpublished). The menu-hints config sends distinct menu words minus `keyterm_skip` (62 terms, ≈ 390 tokens by the live probes, 442 by the conservative estimate). If the menu grows, the engine refuses the list before any request; add plain words to `keyterm_skip` in `engines.yaml` and re-run `scripts/asr.sh live -k deepgram`.
- **Groq free tier**: 20 requests/min, 2,000 requests/day, 7,200 audio seconds/hour, 28,800/day. Paced at 18/min: at exactly 20 a 600-clip run fell into ~3 s rate-limit retries after ~40 calls. One run over ~750 clips takes ~45 min of pacing and fits in a day; a second full run the same day may hit the daily cap (failures are counted, not hidden).
- **Prompts and spelling classes are generated**: after editing the seed menu, `templates.yaml`, `spoken_forms.yaml` or `lexicon.yaml`, run `scripts/asr.sh prompts` and `scripts/asr.sh lexicon --write`, review the diff, and remember that changing prompts invalidates recordings of changed prompts (`check` reports them).
- **faster-whisper never decodes files itself here**: its PyAV path breaks with PyAV 19 (`metadata_errors`); the engine passes a float32 array. Keep it that way, or pin PyAV, before changing the engine.
- **Evals extras** (faster-whisper, sounddevice) are installed by the eval scripts with `--inexact`; a plain `uv sync --frozen` removes them again (harmless, the scripts reinstall).

## Next

Finish **P02**. Needed from Kumar, in this order:

1. **API keys**: Sarvam, Groq, ElevenLabs and Deepgram are in and verified live. ElevenLabs training opt-out done (2026-12-08; `ELEVENLABS_TRAINING_OPT_OUT=true`, and the eval gate no longer refuses real clips). Still missing: `OPENAI_API_KEY` (paid, optional; without it, leave the two OpenAI engines out with `--engine`). Put keys in `.env` yourself (the next script run adds the empty lines; nothing prints them).
2. **OK for paid spend** (estimates at 2026-12-07 list prices, excl. GST, over ~10 min real + ~35 min synthetic): synthetic set 20,892 characters ≈ ₹42; Sarvam STT 2 modes ≈ ₹45 (Sarvam's ₹100 signup credit may cover it); OpenAI 2 configs ≈ $0.41 (≈ ₹38). Total ≈ ₹125. The new providers add ≈ ₹126 at list price (ElevenLabs 2 configs ≈ ₹31, Deepgram 3 configs ≈ ₹74, Groq ≈ ₹21 with the 10 s minimum) but should cost nothing within ElevenLabs' free 4.5 h/month, Deepgram's $200 credit and Groq's free tier. Each command shows its own estimate before spending.
3. **5+ consenting adult speakers**, ~30 prompts each (`scripts/record.sh --speaker S01` … `S05`), 150+ utterances in total. Read them CONSENT.md (v2) first; the helper records consent.

Then: `scripts/asr.sh check`, `scripts/eval.sh asr` (plan for the local models' CPU time: on this laptop the 600 synthetic clips, 28.7 min of audio, took about 1 h with fw-small and 2 h 45 min with fw-large-v3-turbo; an interrupted run resumes; start with `--source real`), commit the results JSON/markdown and the manifest, tick the DoD items that are then true, and **ASK** Kumar which engine becomes pipeline A's default after he sees the real-recordings table.

The repo is public: never commit recordings, consent records, `.env` or raw results (all gitignored); commit author emails are visible.

## Later

- Tighten cart/order callers to the services that really call them once the agent graph is fixed (P05).
- `menu_items.embedding` (pgvector) and fuzzy search: P03.
- Calls and transcript-turn API, recording notice and retention deletion (I7): with the voice phases.
- Outbox relay to Redis/n8n (`published_at`, `attempts` are ready), `REDIS_URL` setting: P09/P10.
- Cart `abandoned` status is in the schema but nothing sets it yet (needs a scheduled job in n8n, not an in-process scheduler).
- `phone_hash` is accepted on carts but nothing computes it yet (gateway, P09); decide salt/pepper then.
- Faster DB tests: the per-test reset (truncate, seed upsert, fresh engines) dominates core test time.
- shadcn/ui and Auth.js (P10); mypy over test code; shellcheck in `lint.sh`; deliberate upgrades (pnpm 12, uv 0.13, TypeScript 7).
- P08 fine-tune must exclude every id in `evals/asr/TEST_SPEAKERS.txt`; keep the ASR normaliser and dish matcher as the shared scorer.
- Streaming STT (P06): the engine protocol here is batch-only, one clip at a time.
- Pipeline A (P06): if Deepgram `multi` is used, send at least ~0.5 s of audio before speech onset (VAD pre-roll); it dropped opening words on synthetic clips that start ~20 ms in. Re-check on real recordings first.
- Synthetic set: if it is ever regenerated, pad each clip with ~0.5 s of leading silence, as a browser capture would have.

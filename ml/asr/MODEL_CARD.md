# Model card: whisper-small for Hinglish restaurant orders

**Status: not trained yet.** The code is ready and tested with a tiny random model. The training waits for recordings by consenting speakers (P02 for the test, new ones for training). Fields marked _open_ are filled from `training.json` and the P02 results file, never by hand from memory.

| | |
|---|---|
| Base model | `openai/whisper-small` at `973afd24965f`, Apache-2.0 |
| Method | LoRA (rank 32) on all attention projections, merged, converted to CTranslate2 with 8-bit weights |
| Task | Transcribe short restaurant orders in Hindi, English and the mix of both |
| Output | Lower case, no punctuation, Hindi in Devanagari, English words in either script |
| Weights (SHA-256) | _open_ |
| Trained on | _open_ (date, GPU, steps) |

## Intended use

Pipeline A of OrderBol, on 16 kHz speech of a guest ordering from the menu of a fictional restaurant (`VOICE_STT=local`). Not meant for dictation, for other languages, or for anything where a wrong word can harm someone. In OrderBol every order is read back and needs a yes, so that a mishearing is noticed.

## Training data

| Source | Licence | Used for | Amount |
|---|---|---|---|
| MUCS 2021, Hindi-English ([OpenSLR 104](https://www.openslr.org/104/)): spoken tutorials | CC BY-SA 4.0 | Mixed speech | at most 40 h, _open_ |
| [FLEURS](https://huggingface.co/datasets/google/fleurs), `hi_in`, training part | CC BY 4.0 | Hindi | at most 10 h, _open_ |
| Own recordings of order phrases, speakers T01 and up | Consent, `CONSENT_TRAINING.md` | Dish names, real voices | _open_ |
| Order phrases spoken by [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M), four Hindi voices | Model: Apache-2.0 | Dish names | 555 phrases per voice, _open_ |

Not used: anything produced by Sarvam, ElevenLabs, Deepgram, OpenAI's or Groq's services. Sarvam's terms (version 2.0, section 10.5 a) forbid it in words; the others were not needed.

While training, clips are changed at random: speed (0.9 to 1.1), several other clips as the noise of a full room (5 to 20 dB below the speaker), and the sound of a phone line (8 kHz, mu-law).

**If the weights are published:** MUCS asks that adapted material carries the same licence. Whether a model is adapted material is not settled, so the careful choice is CC BY-SA 4.0 for the weights, naming both corpora.

## Splits

Whole speakers are kept apart for validation, one in ten of each source. FLEURS names no speakers and is used for training only. Validation only chooses the checkpoint.

The test set is that of P02 and is used once, at the end. `scripts/finetune.sh leakage` refuses the data if it contains a test speaker, a clip that says a test sentence, or a test recording, and prints the counts. What it cannot see is one person with two codes, so the recorder asks.

| Overlap with the test set | Count |
|---|---|
| Speakers | _open_ (must be 0) |
| Sentences | _open_ (must be 0) |
| Recordings | _open_ (must be 0) |

## Results

By the P02 harness (`scripts/eval.sh asr --engine fw-small --engine whisper-small-hinglish --engine <best API>`), never on validation data.

| Test set | Engine | WER | CER | Dish-name error rate | p50 on the laptop's CPU |
|---|---|---|---|---|---|
| Real | base whisper-small | _open_ | _open_ | _open_ | _open_ |
| Real | this model | _open_ | _open_ | _open_ | _open_ |
| Real | best API engine | _open_ | _open_ | _open_ | _open_ |
| Synthetic | the same three | _open_ | _open_ | _open_ | _open_ |

## Limitations known in advance

- One menu. Dish names that are not on it may be bent towards ones that are.
- Few speakers, reading aloud. Real guests hesitate, whisper and talk over each other.
- MUCS are lectures about software, FLEURS is read news; neither sounds like a restaurant.
- The test sentences are new, but they name the same dishes in similar phrases. A good result shows that the model knows this menu, not that it understands Hinglish in general.
- Synthetic voices speak too clearly, and Kokoro's Hindi voices are its weaker ones.

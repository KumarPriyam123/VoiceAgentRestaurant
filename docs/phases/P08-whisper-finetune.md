# P08 — Fine-tune Whisper for Hinglish dish names

**Goal:** your own speech model that beats base Whisper on dish names, measured on P02's untouched test set and served in pipeline A.

**Read first:** CLAUDE.md (I11); P02 harness, normaliser and `TEST_SPEAKERS.txt`; current HF transformers, peft and CTranslate2 docs; licences of every dataset used.

## Build

1. Data:
    - Open Hindi / code-mixed speech corpora with licences that allow this use (record each licence in DECISIONS).
    - New recorded order utterances from speakers **not** in `TEST_SPEAKERS.txt`.
    - Augmentation: background restaurant noise, speed perturbation, simulated 8 kHz telephone audio.
    - Synthetic dish-heavy sentences allowed in training only.
2. Splits by speaker. P02 test speakers never appear in training or validation.
3. `ml/asr/notebooks/finetune_whisper_small_lora.ipynb` (Kaggle T4) plus `ml/asr/train.py`: whisper-small, LoRA on attention projections, fp16, gradient checkpointing, fixed seed, target text normalised exactly like P02.
4. Evaluate with the P02 harness: WER, CER, dish-name error rate vs base whisper-small and vs the best API engine.
5. Export: merge LoRA → CTranslate2 int8 → a new engine in pipeline A selectable by config; measure CPU latency.
6. `ml/asr/MODEL_CARD.md`: data, licences, splits, metrics, limitations.

## Out of scope

Training large models; TTS training.

## Definition of done

- [ ] Before/after table on the same test set, real and synthetic separate.
- [x] Leakage check script: speaker overlap between train and test = 0; sentence overlap reported (and 0 for real test sentences).
- [ ] Fine-tuned model selectable in pipeline A; one live order placed with it.
- [ ] Model card complete.

## Failure mode guarded against

Inflated results from test leakage (same speakers or sentences in train and test), or using data whose licence forbids it.

## Notes (2026-12-24)

Built without recordings and therefore without a trained model; state and evidence in `docs/HANDOFF.md`. Two deviations, both in DECISIONS: target text is not P02's normal form, because that turns "do" (give) into the number 2; and synthetic training clips come from an open model, because Sarvam's terms forbid training on its output.

# Training the speech model

What it is for, its data and its limits: [`MODEL_CARD.md`](MODEL_CARD.md). Commands run from the repository's root.

## Order of work

1. **The test set first** (P02). Without `scripts/record.sh` recordings of at least five speakers there is nothing to measure against, and nobody recorded for the test may record here.
2. **Training recordings.** Other people, codes `T01`, `T02`, …: `scripts/finetune.sh record --speaker T01`. The recorder shows [`CONSENT_TRAINING.md`](CONSENT_TRAINING.md) and needs a signature.
3. **Upload** `data/asr-train` as a **private** Kaggle dataset, without its `consent` folder: that one holds names and stays here.
4. **Kaggle.** Open [`notebooks/finetune_whisper_small_lora.ipynb`](notebooks/finetune_whisper_small_lora.ipynb), choose a T4 GPU, attach the dataset, switch the internet on, run all cells. It fetches the open corpora, makes the synthetic clips, prepares the data (and stops if anything from the test set is in it), trains and converts.
5. **Bring back** `ct2/` as `data/models/whisper-small-hinglish/`, and `training.json` for the model card.
6. **Measure**, once: `scripts/eval.sh asr --engine fw-small --engine whisper-small-hinglish --engine elevenlabs-scribe-v3-menu-hints`. Real and synthetic clips are reported apart.
7. **Use it** in pipeline A: `VOICE_STT=local` in `.env`, then recreate or restart the voice service. The service needs the `local-stt` extra (`uv sync --all-packages --all-extras --frozen --inexact`).
8. Fill in the model card, delete the Kaggle dataset.

`scripts/finetune.sh smoke` runs steps 4 and 5 with a tiny random model on any computer, to check the packages and the code.

## Licences of the data

`data.yaml` names a licence for every source, and the loader accepts only CC0, CC BY, CC BY-SA, Apache-2.0 and a speaker's consent. Synthetic clips must not come from a service whose terms forbid training on its output; Sarvam's do.

"""Repository locations used by the ASR suite."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
EVALS_DIR = REPO_ROOT / "evals"
# Versioned dataset definition: manifests, templates, word lists, configs (git).
ASR_DIR = EVALS_DIR / "asr"
# Aggregated results (git) and per-utterance raw output (gitignored: raw/).
RESULTS_DIR = EVALS_DIR / "results"
RAW_RESULTS_DIR = RESULTS_DIR / "raw"
# Audio, consent records and model weights (gitignored). Overridable: ASR_DATA_DIR.
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "asr"

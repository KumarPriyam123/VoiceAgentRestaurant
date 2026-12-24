"""Local speech-to-text with faster-whisper (CTranslate2 Whisper) on the CPU.

Weights are downloaded once, pinned by Hugging Face commit, into
``ASR_DATA_DIR/models/<repo>/<revision>``; the engine never downloads on its own,
so an eval run can't silently fetch gigabytes. faster-whisper is an optional
extra (``local-asr``) and imported lazily.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

from orderbol_evals.asr.audio import AudioFormatError, pcm_frames, require_dataset_format
from orderbol_evals.asr.config import FasterWhisperConfig
from orderbol_evals.asr.engines.base import Clip, EngineError
from orderbol_evals.asr.paths import REPO_ROOT

# The files faster-whisper loads (the same list its own download_model uses).
MODEL_FILES = [
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.*",
]


def model_dir(models_root: Path, cfg: FasterWhisperConfig) -> Path:
    if cfg.path is not None:
        return REPO_ROOT / cfg.path
    if cfg.repo is None or cfg.revision is None:  # pragma: no cover - the config forbids it
        raise EngineError(f"{cfg.id}: no weights configured")
    return models_root / cfg.repo.replace("/", "--") / cfg.revision


def is_downloaded(models_root: Path, cfg: FasterWhisperConfig) -> bool:
    d = model_dir(models_root, cfg)
    return (d / "model.bin").is_file() and (d / "config.json").is_file()


def download(models_root: Path, cfg: FasterWhisperConfig) -> Path:
    """Fetch the pinned revision from the Hugging Face Hub.

    Calls ``huggingface_hub.snapshot_download`` directly: faster-whisper 1.2.1's
    ``download_model(output_dir=...)`` passes ``local_dir_use_symlinks``, which
    huggingface_hub 2.x no longer accepts.
    """
    if cfg.repo is None:
        raise EngineError(f"{cfg.id} is trained here, not downloaded (ml/asr/README.md)")
    from huggingface_hub import snapshot_download

    target = model_dir(models_root, cfg)
    target.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        cfg.repo,
        revision=cfg.revision,
        local_dir=str(target),
        allow_patterns=MODEL_FILES,
    )
    if not is_downloaded(models_root, cfg):
        raise EngineError(f"download of {cfg.repo}@{cfg.revision} is incomplete")
    return target


class _Segment(Protocol):
    text: str


class _Model(Protocol):
    def transcribe(self, audio: npt.NDArray[np.float32], **kwargs: Any) -> tuple[Any, Any]: ...


def load_samples(clip: Clip) -> npt.NDArray[np.float32]:
    """Dataset WAV (16 kHz mono 16-bit) as float32 in [-1, 1].

    Decoded here rather than by faster-whisper, whose PyAV decoder passes
    ``metadata_errors`` to ``av.open``, which PyAV 19 no longer accepts.
    """
    data = clip.read()
    try:
        require_dataset_format(data)
    except AudioFormatError as exc:
        raise EngineError(f"{clip.utt_id}: {exc}") from exc
    pcm = np.frombuffer(pcm_frames(data), dtype="<i2")
    return (pcm.astype(np.float32) / 32768.0).astype(np.float32)


ModelFactory = Callable[[FasterWhisperConfig, Path], _Model]


def load_model(cfg: FasterWhisperConfig, path: Path) -> _Model:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:  # pragma: no cover - depends on the installed extras
        raise EngineError(
            "faster-whisper is not installed; run with the local-asr extra (scripts/eval.sh does)"
        ) from exc
    model: _Model = WhisperModel(
        str(path),
        device="cpu",
        compute_type=cfg.compute_type,
        cpu_threads=cfg.cpu_threads,
        local_files_only=True,
    )
    return model


class FasterWhisperEngine:
    def __init__(
        self,
        cfg: FasterWhisperConfig,
        models_root: Path,
        factory: ModelFactory = load_model,
    ) -> None:
        self.id = cfg.id
        self.cfg = cfg
        self._root = models_root
        self._factory = factory
        self._model: _Model | None = None
        self.load_seconds: float | None = None
        self._sha256: str | None = None

    def describe(self) -> Mapping[str, object]:
        return {
            "provider": "local",
            "library": "faster-whisper 1.2.1 (CTranslate2)",
            **self._weights(),
            "device": "cpu",
            "compute_type": self.cfg.compute_type,
            "beam_size": self.cfg.beam_size,
            "language": self.cfg.language,
            "load_seconds": self.load_seconds,
        }

    def _weights(self) -> dict[str, object]:
        """What names the weights: the pinned revision, or for our own their checksum."""
        if self.cfg.path is None:
            return {"repo": self.cfg.repo, "revision": self.cfg.revision}
        weights = model_dir(self._root, self.cfg) / "model.bin"
        if self._sha256 is None and weights.is_file():
            with weights.open("rb") as fh:
                self._sha256 = hashlib.file_digest(fh, "sha256").hexdigest()
        return {"path": self.cfg.path, "model_sha256": self._sha256}

    def warm_up(self) -> None:
        if not is_downloaded(self._root, self.cfg):
            raise EngineError(
                f"{self.cfg.id}: no weights in {model_dir(self._root, self.cfg)}; run "
                "scripts/asr.sh models, or train the project's own (ml/asr/README.md)"
            )
        started = time.perf_counter()
        self._model = self._factory(self.cfg, model_dir(self._root, self.cfg))
        self.load_seconds = round(time.perf_counter() - started, 2)

    def transcribe(self, clip: Clip) -> str:
        if self._model is None:
            raise EngineError("warm_up() was not called")
        segments, _info = self._model.transcribe(
            load_samples(clip),
            language=self.cfg.language,
            beam_size=self.cfg.beam_size,
            condition_on_previous_text=False,
            vad_filter=False,
        )
        # segments is a generator: decoding happens while it is consumed
        return " ".join(seg.text.strip() for seg in segments).strip()

    def close(self) -> None:
        self._model = None

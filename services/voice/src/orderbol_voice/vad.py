"""Voice activity detection: speech probability per 32 ms window (512 samples).

``SileroVad`` runs Silero VAD v6.3 (ONNX, MIT) with onnxruntime on the CPU: about
a tenth of a millisecond per window, small enough to run on the event loop (the
load test measures the loop's lag). ``EnergyVad`` is a level threshold, used when
the model is not downloaded and in tests.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import numpy as np

from orderbol_voice.audio import BYTES_PER_SAMPLE, SAMPLE_RATE, to_float

if TYPE_CHECKING:
    from onnxruntime import InferenceSession

WINDOW_SAMPLES = 512
WINDOW_BYTES = WINDOW_SAMPLES * BYTES_PER_SAMPLE
WINDOW_MS = WINDOW_SAMPLES / SAMPLE_RATE * 1000  # 32 ms
CONTEXT_SAMPLES = 64

SILERO_TAG = "v6.3"
SILERO_URL = (
    f"https://raw.githubusercontent.com/snakers4/silero-vad/{SILERO_TAG}"
    "/src/silero_vad/data/silero_vad.onnx"
)
SILERO_GIT_BLOB_SHA1 = "f3aa68d990e039c19832edc9c04f79e473bf71b3"
SILERO_SIZE = 2_204_103


def silero_path(models_root: Path) -> Path:
    return models_root / "silero-vad" / SILERO_TAG / "silero_vad.onnx"


def git_blob_sha1(data: bytes) -> str:
    """The id git (and GitHub's contents API) gives a file: sha1 of "blob <n>\\0" + data."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def silero_is_valid(data: bytes) -> bool:
    return len(data) == SILERO_SIZE and git_blob_sha1(data) == SILERO_GIT_BLOB_SHA1


class Vad(Protocol):
    def reset(self) -> None: ...

    def probability(self, window: bytes) -> float:
        """Speech probability of one 512-sample window of PCM16."""
        ...


class EnergyVad:
    """RMS level threshold mapped to a 0..1 'probability'. Not speech-specific."""

    def __init__(self, threshold_dbfs: float = -40.0) -> None:
        self.threshold_dbfs = threshold_dbfs

    def reset(self) -> None:
        pass

    def probability(self, window: bytes) -> float:
        x = to_float(window)
        rms = float(np.sqrt(np.mean(np.square(x)))) if x.size else 0.0
        dbfs = 20 * np.log10(max(rms, 1e-9))
        return 1.0 if dbfs >= self.threshold_dbfs else 0.0


class SileroVad:
    """One stateful model instance per call (the recurrent state is per stream)."""

    def __init__(self, session: InferenceSession) -> None:
        self._session = session
        self.reset()

    @staticmethod
    def load_session(path: Path) -> InferenceSession:
        """One model session, shared by every call (the state lives in SileroVad)."""
        import onnxruntime  # imported here: the energy fallback needs no model runtime

        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        return onnxruntime.InferenceSession(
            str(path), sess_options=opts, providers=["CPUExecutionProvider"]
        )

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)

    def probability(self, window: bytes) -> float:
        if len(window) != WINDOW_BYTES:
            raise ValueError(f"Silero VAD takes {WINDOW_SAMPLES} samples at 16 kHz")
        x = np.concatenate([self._context, to_float(window)[np.newaxis, :]], axis=1)
        out, self._state = self._session.run(
            None, {"input": x, "state": self._state, "sr": np.array(SAMPLE_RATE, dtype=np.int64)}
        )
        self._context = x[:, -CONTEXT_SAMPLES:]
        return float(out[0][0])

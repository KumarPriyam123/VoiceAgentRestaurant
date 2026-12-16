"""Synthetic test clips with Sarvam text-to-speech (``orderbol-eval asr synth``).

Each of the first ``prompts`` prompts is spoken by every configured voice, at
16 kHz, from its Devanagari text. Clips are written under
``ASR_DATA_DIR/synthetic/tts-<voice>/`` and added to the manifest with
``source=synthetic``. Re-running skips clips that already exist unchanged, so an
interrupted run resumes without paying twice.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx2
from pydantic import SecretStr

from orderbol_evals.asr.audio import (
    AudioFormatError,
    pcm_frames,
    require_dataset_format,
    sha256_bytes,
    wav_bytes,
    write_atomic,
)
from orderbol_evals.asr.config import SyntheticFile
from orderbol_evals.asr.engines.base import EngineError, RetryPolicy, post_with_retries
from orderbol_evals.asr.manifest import Row, audio_path, upsert, utt_id, write_manifest
from orderbol_evals.asr.prompts import Prompt

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
TIMEOUT_S = 60.0


def speaker_id(voice: str) -> str:
    return f"tts-{voice}"


class SarvamTts:
    def __init__(
        self,
        cfg: SyntheticFile,
        api_key: SecretStr | None,
        transport: httpx2.BaseTransport | None = None,
        retry: RetryPolicy | None = None,
    ) -> None:
        if api_key is None or not api_key.get_secret_value():
            raise EngineError("SARVAM_API_KEY is not set; add it to .env to synthesise")
        self.cfg = cfg
        self._retry = retry or RetryPolicy()
        self._client = httpx2.Client(
            headers={"api-subscription-key": api_key.get_secret_value()},
            timeout=TIMEOUT_S,
            transport=transport,
        )

    def synthesize(self, text: str, voice: str) -> bytes:
        """WAV bytes (16 kHz mono 16-bit) for one text."""
        response, _ = post_with_retries(
            self._client,
            SARVAM_TTS_URL,
            retry=self._retry,
            what=f"tts {voice}",
            json={
                "text": text,
                "language_code": self.cfg.language_code,
                "speaker": voice,
                "model": self.cfg.model,
                "speech_sample_rate": self.cfg.sample_rate,
                "output_audio_codec": "wav",
            },
        )
        audios = response.json().get("audios")
        if not isinstance(audios, list) or not audios:
            raise EngineError(f"tts {voice}: response has no audio")
        pcm = b""
        try:
            for chunk in audios:
                data = base64.b64decode(chunk, validate=True)
                require_dataset_format(data)
                pcm += pcm_frames(data)
        except (binascii.Error, AudioFormatError) as exc:
            raise EngineError(f"tts {voice}: unexpected audio ({exc})") from exc
        return wav_bytes(pcm)

    def close(self) -> None:
        self._client.close()


@dataclass(frozen=True)
class SynthPlan:
    prompts: list[Prompt]
    voices: list[str]

    @property
    def characters(self) -> int:
        return sum(len(p.text_deva) for p in self.prompts) * len(self.voices)

    def cost_inr(self, inr_per_1k_chars: float) -> float:
        return self.characters / 1000 * inr_per_1k_chars


def plan(cfg: SyntheticFile, prompts: Sequence[Prompt], voices: Sequence[str] | None) -> SynthPlan:
    chosen = list(voices) if voices else list(cfg.voices)
    unknown = [v for v in chosen if v not in cfg.voices]
    if unknown:
        raise ValueError(f"voices not in synthetic.yaml: {unknown}")
    return SynthPlan(list(prompts[: cfg.prompts]), chosen)


def synthesize_set(
    synth: Callable[[str, str], bytes],
    work: SynthPlan,
    rows: list[Row],
    data_dir: Path,
    manifest_path: Path,
    progress: Callable[[str], None] | None = None,
) -> list[Row]:
    existing = {r.utt_id: r for r in rows}
    for voice in work.voices:
        speaker = speaker_id(voice)
        for i, prompt in enumerate(work.prompts, 1):
            uid = utt_id(speaker, prompt.prompt_id)
            rel = audio_path("synthetic", speaker, prompt.prompt_id)
            target = data_dir / rel
            old = existing.get(uid)
            if old and target.is_file() and sha256_bytes(target.read_bytes()) == old.sha256:
                continue
            data = synth(prompt.text_deva, voice)
            info = require_dataset_format(data)
            write_atomic(target, data)
            row = Row(
                utt_id=uid,
                source="synthetic",
                speaker_id=speaker,
                prompt_id=prompt.prompt_id,
                path=rel,
                duration_ms=info.duration_ms,
                sha256=sha256_bytes(data),
                ref_roman=prompt.text_roman,
                ref_deva=prompt.text_deva,
                dish_ids=prompt.dish_ids,
            )
            rows = upsert(rows, row)
            existing[uid] = row
            write_manifest(manifest_path, rows)
            if progress and (i % 20 == 0 or i == len(work.prompts)):
                progress(f"{speaker}: {i}/{len(work.prompts)}")
    return rows

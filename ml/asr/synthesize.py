"""Speak the training sentences with openly licensed voices (Kokoro-82M, Apache-2.0).

    python ml/asr/synthesize.py --data data/asr-train

Writes synthetic/tts-<voice>/<sentence>.wav, 16 kHz mono 16-bit, and skips what is there.
These clips only train. They never enter the test set, whose synthetic part comes from
another maker's voices. Packages: ml/asr/requirements-voices.txt; downloads the model
(about 330 MB) from Hugging Face at the revision pinned in data.yaml.
"""

from __future__ import annotations

import argparse
import csv
import sys
import wave
from pathlib import Path

import numpy as np
import yaml
from huggingface_hub import hf_hub_download
from kokoro import KModel, KPipeline

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "evals" / "src"))

from orderbol_evals.asr.resample import resample_pcm16  # noqa: E402

KOKORO_RATE, RATE = 24_000, 16_000


def main() -> None:
    parser = argparse.ArgumentParser(description="Speak the training sentences.")
    parser.add_argument("--data", type=Path, required=True)
    out = parser.parse_args().data / "synthetic"
    voices = yaml.safe_load((HERE / "data.yaml").read_text(encoding="utf-8"))["voices"]
    with (HERE / "sentences.csv").open(encoding="utf-8", newline="") as fh:
        sentences = list(csv.DictReader(fh))

    def pinned(name: str) -> str:
        return hf_hub_download(voices["model"], name, revision=voices["revision"])

    model = KModel(
        repo_id=voices["model"],
        config=pinned("config.json"),
        model=pinned(KModel.MODEL_NAMES[voices["model"]]),
    )
    pipeline = KPipeline(lang_code="h", repo_id=voices["model"], model=model.eval())
    for name in voices["names"]:
        voice = pinned(f"voices/{name}.pt")
        folder = out / f"tts-{name}"
        folder.mkdir(parents=True, exist_ok=True)
        for sentence in sentences:
            path = folder / f"{sentence['prompt_id']}.wav"
            if path.exists():
                continue
            parts = [r.audio.cpu().numpy() for r in pipeline(sentence["text_deva"], voice=voice)]
            samples = np.clip(np.concatenate(parts) * 32767, -32768, 32767).astype("<i2")
            unfinished = path.with_suffix(".part")
            with wave.open(str(unfinished), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(RATE)
                wav.writeframes(resample_pcm16(samples.tobytes(), KOKORO_RATE, RATE))
            unfinished.replace(path)
        print(f"{name}: {len(sentences)} clips", flush=True)


if __name__ == "__main__":
    main()

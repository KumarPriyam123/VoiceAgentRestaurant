"""Run ml/asr/train.py from end to end in a minute or two: CPU, tiny random model, no download.

    scripts/finetune.sh smoke

Proves that the pinned packages work together: training with LoRA, choosing a checkpoint,
merging, conversion, and loading the result with the library the services use. It says
nothing about accuracy; the model is random and the clips are tones.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile
import torch
from faster_whisper import WhisperModel
from transformers import (
    GenerationConfig,
    WhisperConfig,
    WhisperFeatureExtractor,
    WhisperForConditionalGeneration,
    WhisperTokenizer,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))

import train

TEXTS = ["दो बटर नान", "एक paneer tikka", "दाल मखनी भेज दो", "तीन लस्सी"]


def tiny_base(folder: Path, tokenizer_json: Path) -> None:
    folder.mkdir()
    shutil.copy(tokenizer_json, folder / "tokenizer.json")
    tokenizer = WhisperTokenizer.from_pretrained(folder, language="hindi", task="transcribe")
    tokenizer.pad_token = "<|endoftext|>"  # noqa: S105 - set by the real model's own files
    tokenizer.save_pretrained(folder)
    WhisperFeatureExtractor().save_pretrained(folder)
    ids = tokenizer.convert_tokens_to_ids
    start, end = ids("<|startoftranscript|>"), ids("<|endoftext|>")
    config = WhisperConfig(
        vocab_size=len(tokenizer),
        d_model=64,
        encoder_layers=2,
        decoder_layers=2,
        encoder_attention_heads=2,
        decoder_attention_heads=2,
        encoder_ffn_dim=128,
        decoder_ffn_dim=128,
        decoder_start_token_id=start,
        bos_token_id=end,
        eos_token_id=end,
        pad_token_id=end,
    )
    torch.manual_seed(1)
    model = WhisperForConditionalGeneration(config)
    model.generation_config = GenerationConfig(
        decoder_start_token_id=start,
        bos_token_id=end,
        eos_token_id=end,
        pad_token_id=end,
        is_multilingual=True,
        lang_to_id={"<|hi|>": ids("<|hi|>"), "<|en|>": ids("<|en|>")},
        task_to_id={"transcribe": ids("<|transcribe|>"), "translate": ids("<|translate|>")},
        no_timestamps_token_id=ids("<|notimestamps|>"),
        suppress_tokens=[],
        begin_suppress_tokens=[end],
        max_length=448,
    )
    model.save_pretrained(folder)


def tiny_data(root: Path) -> None:
    lists: dict[str, list[str]] = {"train": [], "validation": []}
    (root / "prepared").mkdir(parents=True)
    for n in range(8):
        name = f"clip{n}.wav"
        seconds = 1 + n % 3
        t = np.arange(seconds * train.RATE) / train.RATE
        soundfile.write(root / name, 0.3 * np.sin(2 * np.pi * (200 + 50 * n) * t), train.RATE)
        row = {
            "source": "own" if n % 2 else "open",
            "audio": name,
            "start_ms": 0,
            "end_ms": seconds * 1000,
            "text": TEXTS[n % len(TEXTS)],
        }
        lists["validation" if n >= 6 else "train"].append(json.dumps(row, ensure_ascii=False))
    for split, lines in lists.items():
        (root / "prepared" / f"{split}.jsonl").write_text("\n".join(lines) + "\n", "utf-8")
    (root / "prepared" / "summary.json").write_text('{"sources": {}}\n', "utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokenizer", type=Path, required=True, help="a Whisper tokenizer.json")
    tokenizer = parser.parse_args().tokenizer
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        tiny_base(work / "base", tokenizer)
        tiny_data(work / "data")
        out = work / "out"
        command = ["--data", work / "data", "--out", out, "--base", work / "base", "--rank", 4]
        command += ["--max-steps", 4, "--eval-steps", 2, "--batch", 2, "--workers", 0]
        report = train.main([str(a) for a in command])
        assert report["steps"] == 4
        assert (out / "adapter" / "adapter_model.safetensors").is_file()
        model = WhisperModel(str(out / "ct2"), device="cpu", compute_type="int8")
        audio, _ = soundfile.read(work / "data" / "clip0.wav", dtype="float32")
        segments, _ = model.transcribe(
            audio, language="hi", beam_size=1, temperature=0.0, max_new_tokens=8
        )
        heard = " ".join(s.text for s in segments)
        print(json.dumps(report["packages"]))
        print(f"the converted model loads and answers ({len(heard)} characters of noise)")
        del model


if __name__ == "__main__":
    main()

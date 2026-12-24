"""Fine-tune whisper-small on Hinglish restaurant orders with LoRA (P08).

    python ml/asr/train.py --data data/asr-train --out runs/whisper-small-hinglish

Reads the lists that `scripts/finetune.sh prepare` writes, so the leakage check has always
run before. Leaves in the output folder:

    adapter/        the LoRA weights alone
    ct2/            merged and converted for faster-whisper, 8-bit: what the services load
    training.json   settings, versions, data summary, error rates, SHA-256 of the result

Meant for one GPU with 16 GB (Kaggle T4). `ml/asr/smoke.py` runs all of it on a CPU with a
tiny random model. Packages: ml/asr/requirements.txt.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import sys
from pathlib import Path
from typing import Any

import jiwer
import numpy as np
import soundfile
import torch
from ctranslate2.converters import TransformersConverter
from peft import LoraConfig, get_peft_model
from torch.nn.utils.rnn import pad_sequence
from transformers import (
    Seq2SeqTrainer,
    Seq2SeqTrainingArguments,
    WhisperFeatureExtractor,
    WhisperForConditionalGeneration,
    WhisperTokenizer,
)

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "evals" / "src"), str(REPO / "services" / "voice" / "src")]

from orderbol_evals.asr.augment import Augmentation, augment  # noqa: E402

BASE = "openai/whisper-small"
BASE_REVISION = "973afd24965f72e36ca33b3055d56a652f456b4d"
RATE = 16_000
MAX_LABEL_TOKENS = 448  # the length of Whisper's decoder
ROOM_VOICES = 3  # clips played at once to make the noise of a restaurant
IGNORED = -100  # label value the loss skips
PACKAGES = ("torch", "transformers", "peft", "accelerate", "ctranslate2")

Row = dict[str, Any]


def read_rows(path: Path) -> list[Row]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def load_audio(row: Row, root: Path) -> np.ndarray:
    start, stop = (row[k] * RATE // 1000 for k in ("start_ms", "end_ms"))
    path = root / row["audio"]
    rate = soundfile.info(path).samplerate
    if rate != RATE:
        raise ValueError(f"{path}: {rate} Hz, expected {RATE}")
    audio, _ = soundfile.read(path, start=start, stop=stop, dtype="float32", always_2d=True)
    return audio.mean(axis=1)


class Clips(torch.utils.data.Dataset):
    """Clips as Whisper's input features and label tokens. With ``how`` set, every read
    of a clip gives another random version of it."""

    def __init__(
        self,
        rows: list[Row],
        root: Path,
        features: WhisperFeatureExtractor,
        tokenizer: WhisperTokenizer,
        how: Augmentation | None,
    ) -> None:
        self.root, self.features, self.how = root, features, how
        labelled = [(row, tokenizer(row["text"]).input_ids) for row in rows]
        self.items = [(row, ids) for row, ids in labelled if len(ids) <= MAX_LABEL_TOKENS]
        self.too_long = len(rows) - len(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def __getitem__(self, index: int) -> dict[str, torch.Tensor]:
        row, ids = self.items[index]
        audio = load_audio(row, self.root)
        if self.how is not None:
            # torch seeds its generator per worker and epoch, from the run's seed
            rng = np.random.default_rng(int(torch.randint(2**31 - 1, (1,))))
            picks = rng.integers(len(self.items), size=ROOM_VOICES)
            others = [load_audio(self.items[i][0], self.root) for i in picks if i != index]
            audio = augment(audio, others, rng, self.how)
        found = self.features(audio, sampling_rate=RATE, return_tensors="pt")
        # The model puts the start token in front of the labels itself.
        return {"input_features": found.input_features[0], "labels": torch.tensor(ids[1:])}


def collate(items: list[dict[str, torch.Tensor]]) -> dict[str, torch.Tensor]:
    return {
        "input_features": torch.stack([i["input_features"] for i in items]),
        "labels": pad_sequence(
            [i["labels"] for i in items], batch_first=True, padding_value=IGNORED
        ),
    }


def word_error_rate(tokenizer: WhisperTokenizer) -> Any:
    """Plain word error rate, to compare checkpoints of one run. Published figures come
    from the P02 harness, which also knows about spellings and dish names."""

    def compute(prediction: Any) -> dict[str, float]:
        pad = tokenizer.pad_token_id
        wanted = np.where(prediction.label_ids == IGNORED, pad, prediction.label_ids)
        got = np.where(prediction.predictions == IGNORED, pad, prediction.predictions)
        references = tokenizer.batch_decode(wanted, skip_special_tokens=True)
        hypotheses = tokenizer.batch_decode(got, skip_special_tokens=True)
        return {"wer": jiwer.wer(references, [h.strip().lower() for h in hypotheses])}

    return compute


def parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Fine-tune whisper-small with LoRA.")
    p.add_argument("--data", type=Path, required=True, help="training data folder")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--base", default=BASE, help="model id or folder")
    p.add_argument("--revision", default=BASE_REVISION)
    p.add_argument("--epochs", type=float, default=3)
    p.add_argument("--max-steps", type=int, default=-1, help="stop early (smoke runs)")
    p.add_argument("--eval-steps", type=int, default=500)
    p.add_argument("--eval-clips", type=int, default=400, help="validation clips used")
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--learning-rate", type=float, default=1e-3)
    p.add_argument("--rank", type=int, default=32)
    p.add_argument("--repeat-orders", type=int, default=5, help="times an order clip is seen")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--seed", type=int, default=20261224)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> dict[str, Any]:
    args = parse(argv)
    prepared = args.data / "prepared"
    summary = json.loads((prepared / "summary.json").read_text(encoding="utf-8"))
    rows = {split: read_rows(prepared / f"{split}.jsonl") for split in ("train", "validation")}
    if not all(rows.values()):
        raise SystemExit("prepared data has no training or no validation clips")
    # Orders are a small part of the data and the reason for all of it.
    orders = [r for r in rows["train"] if r["source"] in ("own", "synthetic")]
    rows["train"] += orders * (args.repeat_orders - 1)
    # the lists begin with the orders; the open corpora follow in a shuffled order
    rows["validation"] = rows["validation"][: args.eval_clips]

    where = {} if Path(args.base).is_dir() else {"revision": args.revision}
    features = WhisperFeatureExtractor.from_pretrained(args.base, **where)
    tokenizer = WhisperTokenizer.from_pretrained(
        args.base, language="hindi", task="transcribe", **where
    )
    model = WhisperForConditionalGeneration.from_pretrained(args.base, dtype=torch.float32, **where)
    model.config.use_cache = False  # of no use with gradient checkpointing
    model.generation_config.language = "hi"
    model.generation_config.task = "transcribe"
    model.generation_config.forced_decoder_ids = None
    how = Augmentation()
    train = Clips(rows["train"], args.data, features, tokenizer, how)
    validation = Clips(rows["validation"], args.data, features, tokenizer, None)

    torch.manual_seed(args.seed)
    model = get_peft_model(
        model,
        LoraConfig(
            r=args.rank,
            lora_alpha=2 * args.rank,
            lora_dropout=0.05,
            target_modules=["q_proj", "k_proj", "v_proj", "out_proj"],
        ),
    )
    trainable, total = model.get_nb_trainable_parameters()
    print(f"{len(train)} training clips, {len(validation)} validation clips", flush=True)
    print(f"{trainable:,} of {total:,} weights are trained", flush=True)

    trainer = Seq2SeqTrainer(
        model=model,
        args=Seq2SeqTrainingArguments(
            output_dir=str(args.out / "checkpoints"),
            num_train_epochs=args.epochs,
            max_steps=args.max_steps,
            per_device_train_batch_size=args.batch,
            per_device_eval_batch_size=args.batch,
            learning_rate=args.learning_rate,
            warmup_steps=0.1,  # below 1: a share of all steps
            fp16=torch.cuda.is_available(),
            gradient_checkpointing=True,
            gradient_checkpointing_kwargs={"use_reentrant": False},
            eval_strategy="steps",
            eval_steps=args.eval_steps,
            save_strategy="steps",
            save_steps=args.eval_steps,
            save_total_limit=2,
            load_best_model_at_end=True,
            metric_for_best_model="wer",
            greater_is_better=False,
            predict_with_generate=True,
            generation_max_length=MAX_LABEL_TOKENS // 2,
            logging_steps=25,
            seed=args.seed,
            dataloader_num_workers=args.workers,
            remove_unused_columns=False,
            label_names=["labels"],
            report_to="none",
        ),
        train_dataset=train,
        eval_dataset=validation,
        data_collator=collate,
        compute_metrics=word_error_rate(tokenizer),
    )
    before = trainer.evaluate()["eval_wer"]
    trainer.train()
    after = trainer.evaluate()["eval_wer"]
    print(f"validation word error rate: {before:.3f} before, {after:.3f} after", flush=True)

    model.save_pretrained(args.out / "adapter")
    merged = args.out / "merged"
    model.merge_and_unload().save_pretrained(merged)
    tokenizer.save_pretrained(merged)
    features.save_pretrained(merged)
    TransformersConverter(
        str(merged), copy_files=["tokenizer.json", "preprocessor_config.json"]
    ).convert(str(args.out / "ct2"), quantization="int8", force=True)

    report = {
        "base": args.base,
        "revision": args.revision if where else None,
        "settings": {k: v for k, v in vars(args).items() if k not in ("data", "out", "base")},
        "augmentation": vars(how),
        "packages": {name: importlib.metadata.version(name) for name in PACKAGES},
        "device": torch.cuda.get_device_name() if torch.cuda.is_available() else "cpu",
        "clips": {"train": len(train), "validation": len(validation)},
        "left_out_too_long": train.too_long + validation.too_long,
        "data": summary,
        "validation_wer": {"before": before, "after": after},
        "steps": trainer.state.global_step,
        "model_sha256": hashlib.sha256((args.out / "ct2" / "model.bin").read_bytes()).hexdigest(),
    }
    (args.out / "training.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return report


if __name__ == "__main__":
    main()

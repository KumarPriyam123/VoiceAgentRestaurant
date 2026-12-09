"""Build the noisy resolve set from P02 speech-recognition hypotheses.

For every clip an engine transcribed, the dish spans of the reference prompt are
found with the P02 dish matcher, aligned word by word to the hypothesis
(jiwer), and the hypothesis words under each span become one fragment: what the
engine actually wrote where the guest said the dish name. A fragment is "noisy"
when its normalised form differs from the reference span's.

The P02 audio is synthetic (Sarvam TTS voices), so these strings are
**synthetic-audio hypotheses**, labelled as such in the dataset; they contain no
personal data. The raw per-clip files are gitignored, so the dataset file
records which ones it came from, and this builder re-creates it exactly from
the same files.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jiwer
import yaml

from orderbol_core.search.hinglish import tokenize
from orderbol_evals.asr.dishes import DishMatcher
from orderbol_evals.asr.text import Normaliser
from orderbol_evals.asr.vocab import Vocabulary


@dataclass(frozen=True)
class Fragment:
    text: str  # hypothesis words under the dish span, as the engine wrote them
    expected: str  # dish slug
    engine: str
    utt_id: str
    reference: str  # reference words of the span (normalised)
    heard: str  # hypothesis words of the span (normalised)
    missed_in_p02: bool  # the P02 dish matcher did not find this dish


def _hyp_span(alignment: Sequence[Any], start: int, end: int) -> list[int]:
    picked: list[int] = []
    for chunk in alignment:
        rs, re_, hs, he = (
            chunk.ref_start_idx,
            chunk.ref_end_idx,
            chunk.hyp_start_idx,
            chunk.hyp_end_idx,
        )
        if chunk.type == "insert":
            if start < rs < end:
                picked.extend(range(hs, he))
            continue
        if chunk.type == "delete":
            continue
        lo, hi = max(rs, start), min(re_, end)
        if lo >= hi:
            continue
        if (re_ - rs) == (he - hs):
            picked.extend(range(hs + (lo - rs), hs + (hi - rs)))
        else:  # uneven substitution: take the whole hypothesis side
            picked.extend(range(hs, he))
    if not picked:
        return []
    return list(range(min(picked), max(picked) + 1))


def fragments_of_line(
    line: dict[str, Any], matcher: DishMatcher, normaliser: Normaliser
) -> list[Fragment]:
    if line.get("error") or not line.get("hypothesis"):
        return []
    ref_tokens = line["reference_norm"].split()
    hyp_tokens = line["hypothesis_norm"].split()
    raw = tokenize(line["hypothesis"])
    # Map normalised hypothesis tokens back to the engine's words, one to one.
    per_token = [normaliser.tokens(t) for t in raw]
    if [t for toks in per_token for t in toks] != hyp_tokens or any(
        len(toks) != 1 for toks in per_token
    ):
        return []
    if not ref_tokens or not hyp_tokens:
        return []
    alignment = jiwer.process_words(" ".join(ref_tokens), " ".join(hyp_tokens)).alignments[0]
    missed = set(line.get("dishes_missed") or [])
    out: list[Fragment] = []
    for match in matcher.find_tokens(ref_tokens):
        span = _hyp_span(alignment, match.start, match.end)
        if not span:
            continue
        out.append(
            Fragment(
                text=" ".join(raw[i] for i in span),
                expected=match.slug,
                engine=line["engine"],
                utt_id=line["utt_id"],
                reference=" ".join(ref_tokens[match.start : match.end]),
                heard=" ".join(hyp_tokens[i] for i in span),
                missed_in_p02=match.slug in missed,
            )
        )
    return out


def read_lines(paths: Iterable[Path], skip_engines: dict[Path, set[str]]) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for path in paths:
        skip = skip_engines.get(path, set())
        for raw in path.read_text(encoding="utf-8").splitlines():
            if raw.strip():
                line = json.loads(raw)
                if line["engine"] not in skip:
                    lines.append(line)
    return lines


def select(
    fragments: Sequence[Fragment], n_test: int, n_dev: int
) -> tuple[list[Fragment], list[Fragment]]:
    """Noisy fragments only, half the P02 matcher missed and half it still found.

    Deterministic: candidates are ordered by a hash of their text, so the same
    raw files always give the same sets. One fragment per (dish, heard form),
    and at most two per dish.
    """
    noisy = [f for f in fragments if f.heard != f.reference]
    unique: dict[tuple[str, str], Fragment] = {}
    for f in sorted(noisy, key=lambda f: (not f.missed_in_p02, f.engine, f.utt_id, f.text)):
        unique.setdefault((f.expected, f.heard), f)

    def key(f: Fragment) -> str:
        return hashlib.sha256(f"{f.expected}|{f.heard}".encode()).hexdigest()

    def take(pool: Sequence[Fragment], n: int, used: dict[str, int]) -> list[Fragment]:
        out: list[Fragment] = []
        for limit in (1, 2):  # widen the per-dish quota only when needed
            for f in pool:
                if len(out) >= n:
                    return out
                if f not in out and used[f.expected] < limit:
                    out.append(f)
                    used[f.expected] += 1
        return out

    ordered = sorted(unique.values(), key=key)
    used: dict[str, int] = defaultdict(int)
    half = (n_test + n_dev + 1) // 2
    missed = take([f for f in ordered if f.missed_in_p02], half, used)
    found = take([f for f in ordered if not f.missed_in_p02], n_test + n_dev - len(missed), used)
    # Every fourth pick of each kind goes to dev, so both sets hold misses and recoveries.
    dev_missed = missed[::4][: (n_dev + 1) // 2]
    dev = dev_missed + found[::4][: n_dev - len(dev_missed)]
    rest_missed = [f for f in missed if f not in dev]
    rest_found = [f for f in found if f not in dev]
    test = [f for pair in zip(rest_missed, rest_found, strict=False) for f in pair]
    test += rest_missed[len(rest_found) :] + rest_found[len(rest_missed) :]
    return test[:n_test], dev


def dataset_yaml(items: Sequence[Fragment], sources: Sequence[Path], purpose: str) -> str:
    def sha(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()

    doc = {
        "purpose": purpose,
        "audio": "synthetic: P02 clips voiced by Sarvam bulbul:v4-flash (TTS), not real speech",
        "label": "synthetic-audio hypotheses",
        "built_by": "orderbol-eval menu-search build-resolve",
        "sources": [{"file": p.name, "sha256": sha(p)} for p in sources],
        "items": [
            {
                "id": f"r{i + 1:02d}",
                "text": f.text,
                "expected": f.expected,
                "engine": f.engine,
                "utt_id": f.utt_id,
                "missed_in_p02": f.missed_in_p02,
            }
            for i, f in enumerate(items)
        ],
    }
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=100)


def build(
    raw_files: Sequence[Path], skip_engines: dict[Path, set[str]], out_dir: Path
) -> tuple[int, int]:
    vocab = Vocabulary.load()
    normaliser = vocab.normaliser
    matcher = DishMatcher(vocab.items, normaliser)
    fragments: list[Fragment] = []
    for line in read_lines(raw_files, skip_engines):
        fragments.extend(fragments_of_line(line, matcher, normaliser))
    test, dev = select(fragments, n_test=40, n_dev=15)
    (out_dir / "resolve.yaml").write_bytes(
        dataset_yaml(test, raw_files, "P03 resolve accuracy (reported)").encode()
    )
    (out_dir / "resolve_dev.yaml").write_bytes(
        dataset_yaml(dev, raw_files, "P03 threshold tuning only (never reported)").encode()
    )
    return len(test), len(dev)

"""Reciprocal Rank Fusion (Cormack, Clarke and Buettcher, SIGIR 2009).

Each ranked list contributes ``1 / (k + rank)`` (rank from 1) to every item it
holds. Only ranks are used, so lists with incomparable scores (trigram
similarity, full-text rank, cosine distance) fuse without calibration.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Sequence

# DECISIONS (P03): k = 60, the value from the original paper.
RRF_K = 60


def rrf[K: Hashable](lists: Iterable[Sequence[K]], k: int = RRF_K) -> list[tuple[K, float]]:
    """Fused (item, score) pairs, best first; ties keep first-seen order."""
    if k < 1:
        raise ValueError("k must be >= 1")
    scores: dict[K, float] = {}
    for ranked in lists:
        for rank, key in enumerate(ranked, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: -kv[1])

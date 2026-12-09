"""What the guest actually heard of an interrupted reply.

Each reply sentence is one audio segment. Segments played to the end were heard
whole; of the segment that was cut, the share of its words matching the share of
its audio played (rounded down to whole words); later segments not at all.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Segment:
    text: str
    duration_ms: float
    played_ms: float


def heard_text(segments: Sequence[Segment]) -> str:
    parts: list[str] = []
    for seg in segments:
        if seg.duration_ms <= 0:
            continue
        share = min(1.0, max(0.0, seg.played_ms / seg.duration_ms))
        if share >= 0.98:  # the tail of a sentence is usually silence
            parts.append(seg.text)
            continue
        words = seg.text.split()
        kept = int(len(words) * share)
        if kept:
            parts.append(" ".join(words[:kept]))
        break
    return " ".join(parts)

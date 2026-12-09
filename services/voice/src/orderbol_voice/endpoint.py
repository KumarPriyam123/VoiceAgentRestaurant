"""Endpointing: turns per-window speech probabilities into utterances.

Speech starts after ``min_speech_ms`` of windows above the threshold (the
pre-roll before it is kept, so first syllables are not cut); it ends after
``silence_ms`` below it, or when the utterance reaches ``max_utterance_ms``.
Utterances shorter than ``min_speech_ms`` of speech are dropped as noise.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Literal

from orderbol_voice.vad import WINDOW_MS


@dataclass(frozen=True)
class EndpointConfig:
    threshold: float = 0.5
    min_speech_ms: float = 200.0
    silence_ms: float = 700.0
    pre_roll_ms: float = 300.0
    max_utterance_ms: float = 15_000.0


@dataclass(frozen=True)
class SpeechStarted:
    kind: Literal["start"] = "start"


@dataclass(frozen=True)
class SpeechEnded:
    audio: bytes
    speech_ms: float
    cut: bool  # ended by max_utterance_ms, not by silence
    kind: Literal["end"] = "end"


Event = SpeechStarted | SpeechEnded


class Endpointer:
    def __init__(self, config: EndpointConfig | None = None) -> None:
        self.config = config or EndpointConfig()
        self._pre: deque[bytes] = deque(maxlen=max(1, round(self.config.pre_roll_ms / WINDOW_MS)))
        self.reset()

    def reset(self) -> None:
        self._pre.clear()
        self._candidate: list[bytes] = []  # windows of speech not yet long enough
        self._utterance: list[bytes] = []
        self._in_speech = False
        self._speech_windows = 0
        self._silent_windows = 0

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def feed(self, window: bytes, probability: float) -> list[Event]:
        c = self.config
        speech = probability >= c.threshold
        if not self._in_speech:
            if not speech:
                if self._candidate:  # a blip: back into the pre-roll
                    self._pre.extend(self._candidate)
                    self._candidate = []
                self._pre.append(window)
                return []
            self._candidate.append(window)
            if len(self._candidate) * WINDOW_MS < c.min_speech_ms:
                return []
            self._in_speech = True
            self._utterance = [*self._pre, *self._candidate]
            self._speech_windows = len(self._candidate)
            self._silent_windows = 0
            self._pre.clear()
            self._candidate = []
            return [SpeechStarted()]
        self._utterance.append(window)
        if speech:
            self._speech_windows += 1
            self._silent_windows = 0
        else:
            self._silent_windows += 1
        if self._silent_windows * WINDOW_MS >= c.silence_ms:
            return [self._end(cut=False)]
        if len(self._utterance) * WINDOW_MS >= c.max_utterance_ms:
            return [self._end(cut=True)]
        return []

    def _end(self, *, cut: bool) -> SpeechEnded:
        audio = b"".join(self._utterance)
        event = SpeechEnded(audio, self._speech_windows * WINDOW_MS, cut)
        self._utterance = []
        self._in_speech = False
        self._speech_windows = 0
        self._silent_windows = 0
        return event

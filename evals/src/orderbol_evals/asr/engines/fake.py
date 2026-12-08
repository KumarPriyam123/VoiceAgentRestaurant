"""A scripted engine for unit tests and dry runs: no network, no models."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from orderbol_evals.asr.engines.base import Clip, EngineError


class FakeEngine:
    def __init__(
        self,
        engine_id: str,
        transcripts: Mapping[str, str] | Callable[[Clip], str],
        fail: set[str] | None = None,
        on_call: Callable[[Clip], None] | None = None,
    ) -> None:
        self.id = engine_id
        self._transcripts = transcripts
        self._fail = fail or set()
        self._on_call = on_call
        self.warmed = False
        self.closed = False

    def describe(self) -> Mapping[str, object]:
        return {"provider": "fake"}

    def warm_up(self) -> None:
        self.warmed = True

    def transcribe(self, clip: Clip) -> str:
        if self._on_call:
            self._on_call(clip)
        if clip.utt_id in self._fail:
            raise EngineError(f"{self.id} {clip.utt_id}: scripted failure")
        if callable(self._transcripts):
            return self._transcripts(clip)
        return self._transcripts.get(clip.utt_id, "")

    def close(self) -> None:
        self.closed = True

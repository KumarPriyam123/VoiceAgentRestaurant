"""Pytest plugin: the ``exported_spans`` fixture, spans exactly as they would be exported."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from typing import Any

import pytest

# OpenTelemetry is imported inside the fixture: this plugin loads in every test run.


class Exported:
    """What left the process. Read it as often as needed; it empties per test."""

    def __init__(self, memory: Any) -> None:
        self._memory = memory

    @property
    def spans(self) -> Sequence[Any]:
        finished: Sequence[Any] = self._memory.get_finished_spans()
        return finished

    def named(self, name: str) -> list[Any]:
        return [s for s in self.spans if s.name == name]

    def text(self) -> str:
        """Everything in every span, for "this appears nowhere" checks."""
        return json.dumps([json.loads(s.to_json()) for s in self.spans], ensure_ascii=False)


_exporter: Any = None


@pytest.fixture
def exported_spans() -> Iterator[Exported]:
    """Tracing on for one test, through the same redacting exporter as in production."""
    global _exporter
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from pycommon.tracing import RedactingExporter, build_provider

    if _exporter is None:  # the global provider can be set only once per process
        _exporter = InMemorySpanExporter()
        provider = build_provider("test", [RedactingExporter(_exporter)], batch=False)
        trace.set_tracer_provider(provider)
    _exporter.clear()
    yield Exported(_exporter)
    _exporter.clear()

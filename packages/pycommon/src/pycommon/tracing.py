"""OpenTelemetry tracing shared by every Python service.

One call is one trace: the call page starts it, and every service it passes through adds
spans. Trace context travels in the W3C ``traceparent`` header (a browser cannot set
headers on a WebSocket, so the voice service also reads it from the query string).

What a span may hold (I7): names, ids, timings, counts, tokens and money. Never what
anyone said, and never an exception's message, which can quote its input. The exporter
wrapper enforces the second rule and masks phone numbers in whatever is left, for our
spans and for those of libraries.

Tracing is off until ``OTEL_EXPORTER_OTLP_ENDPOINT`` is set.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qs

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.types import Scope

from pycommon.log import _mask_value, call_id_var, request_id_var
from pycommon.settings import BaseServiceSettings, LangfuseSettings, secret_value

log = logging.getLogger("orderbol.tracing")

CALL_ID = "call_id"
SESSION_ID = "session.id"  # Langfuse groups the traces and spans of one call by it
LANGFUSE_ROOT = "langfuse.trace.name"  # marks the span that is a trace's root in Langfuse
# Opaque ids, never masked: a run of digits in one is not a phone number.
_IDS = frozenset({CALL_ID, SESSION_ID, "request_id"})
_DROPPED = frozenset({"exception.message", "exception.stacktrace"})
_UNTRACED = frozenset({"/healthz", "/readyz"})

_w3c = TraceContextTextMapPropagator()


# ---------- what leaves the process ----------


def _clean(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    return {
        key: value if key in _IDS else _mask_value(value, key)
        for key, value in (attributes or {}).items()
        if key not in _DROPPED
    }


def redact(span: ReadableSpan, *, root: bool = False) -> ReadableSpan:
    """A copy of ``span`` that is safe to send. ``root`` drops its parent."""
    return ReadableSpan(
        name=_mask_value(span.name),
        context=span.context,
        parent=None if root else span.parent,
        resource=span.resource,
        attributes=_clean(span.attributes),
        events=[Event(_mask_value(e.name), _clean(e.attributes), e.timestamp) for e in span.events],
        links=span.links,
        kind=span.kind,
        status=Status(span.status.status_code),  # the description can quote input
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class RedactingExporter(SpanExporter):
    """The only way spans leave a service: every exporter is wrapped in this one."""

    def __init__(self, inner: SpanExporter, *, langfuse: bool = False) -> None:
        self._inner = inner
        self._langfuse = langfuse

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        # Langfuse does not get the web server's span, so the call's own span is its root.
        return self._inner.export(
            [
                redact(s, root=self._langfuse and LANGFUSE_ROOT in (s.attributes or {}))
                for s in spans
            ]
        )

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._inner.force_flush(timeout_millis)


class CallIdProcessor(SpanProcessor):
    """Puts the call's id on every span, whoever starts it."""

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        call_id = call_id_var.get()
        if call_id is not None:
            span.set_attributes({CALL_ID: call_id, SESSION_ID: call_id})


# ---------- setup ----------


def build_provider(
    service: str, exporters: Sequence[SpanExporter], *, ratio: float = 1.0, batch: bool = True
) -> TracerProvider:
    """``exporters`` must already redact; tests pass ``batch=False`` to see spans at once."""
    # By trace id, not by the caller's "sampled" flag: a browser starts these traces and
    # does not get to choose. Every service with the same ratio keeps the same traces.
    by_id = TraceIdRatioBased(ratio)
    provider = TracerProvider(
        sampler=ParentBased(by_id, remote_parent_sampled=by_id, remote_parent_not_sampled=by_id),
        resource=Resource.create({SERVICE_NAME: f"orderbol-{service}"}),
    )
    provider.add_span_processor(CallIdProcessor())
    for exporter in exporters:
        provider.add_span_processor(
            BatchSpanProcessor(exporter) if batch else SimpleSpanProcessor(exporter)
        )
    return provider


def _exporters(settings: BaseServiceSettings) -> list[SpanExporter]:
    # Imported here: a service that does not trace never loads the exporter.
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    found: list[SpanExporter] = []
    if settings.otel_exporter_otlp_endpoint:
        url = settings.otel_exporter_otlp_endpoint.rstrip("/") + "/v1/traces"
        found.append(RedactingExporter(OTLPSpanExporter(endpoint=url)))
    if isinstance(settings, LangfuseSettings) and settings.langfuse_on:
        # https://langfuse.com/integrations/native/opentelemetry (2026-12-24)
        headers = {
            "Authorization": f"Bearer {secret_value(settings.langfuse_secret_key)}",
            "langfuse-project-id": settings.langfuse_project_id or "",
            "x-langfuse-ingestion-version": "4",
        }
        url = settings.langfuse_base_url.rstrip("/") + "/api/public/otel/v1/traces"
        inner = OTLPSpanExporter(endpoint=url, headers=headers)
        found.append(RedactingExporter(inner, langfuse=True))
    return found


def configure_tracing(service: str, settings: BaseServiceSettings) -> bool:
    """Start exporting spans if this service is configured to; once per process."""
    if isinstance(trace.get_tracer_provider(), TracerProvider):
        return True
    exporters = _exporters(settings)
    if not exporters:
        return False
    trace.set_tracer_provider(
        build_provider(service, exporters, ratio=settings.otel_traces_sampler_arg)
    )
    log.info("tracing on", extra={"exporters": len(exporters)})
    return True


# ---------- spans ----------


@contextmanager
def span(
    name: str,
    attributes: Mapping[str, Any] | None = None,
    *,
    kind: SpanKind = SpanKind.INTERNAL,
    context: Context | None = None,
) -> Iterator[trace.Span]:
    """A current span. An exception marks it as failed by type only; a cancelled task
    (the guest interrupted) is not a failure. Attributes that are None are left out."""
    with trace.get_tracer("orderbol").start_as_current_span(
        name,
        context=context,
        kind=kind,
        attributes={k: v for k, v in (attributes or {}).items() if v is not None},
        record_exception=False,
        set_status_on_exception=False,
    ) as current:
        try:
            yield current
        except asyncio.CancelledError:
            current.set_attribute("cancelled", True)
            raise
        except Exception as exc:
            fail(current, type(exc).__name__)
            raise


def fail(current: trace.Span, error_type: str) -> None:
    current.set_attribute("error.type", error_type)
    current.set_status(StatusCode.ERROR)


def set_call_id(call_id: str) -> None:
    """The call now has an id: this context's logs, spans and requests carry it."""
    call_id_var.set(call_id)
    trace.get_current_span().set_attributes({CALL_ID: call_id, SESSION_ID: call_id})


# ---------- between services ----------


def outbound_headers() -> dict[str, str]:
    """The headers that tie a request to another service to this request, call and trace."""
    headers: dict[str, str] = {}
    _w3c.inject(headers)
    if (request_id := request_id_var.get()) is not None:
        headers["x-request-id"] = request_id
    if (call_id := call_id_var.get()) is not None:
        headers["x-call-id"] = call_id
    return headers


async def add_outbound_headers(request: Any) -> None:
    """An httpx2 request hook: ``AsyncClient(event_hooks={"request": [add_outbound_headers]})``."""
    request.headers.update(outbound_headers())


def current_traceparent() -> str | None:
    """To store beside an event, so that work done later joins the same trace."""
    return outbound_headers().get("traceparent")


def parent_context(traceparent: str | None) -> Context | None:
    """The remote parent, or None when there is none or it is malformed."""
    if not traceparent:
        return None
    context = _w3c.extract({"traceparent": traceparent})
    return context if trace.get_current_span(context).get_span_context().is_valid else None


def _incoming(scope: Scope) -> str | None:
    for key, value in scope.get("headers", []):
        if key == b"traceparent":
            return str(value.decode("latin-1"))
    if scope["type"] == "websocket":
        found = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("traceparent")
        return found[0] if found else None
    return None


@contextmanager
def server_span(scope: Scope) -> Iterator[trace.Span]:
    """The span of one incoming HTTP request or WebSocket. Probes are not traced."""
    path = scope.get("path", "")
    if path in _UNTRACED:
        yield trace.INVALID_SPAN
        return
    method = "WS" if scope["type"] == "websocket" else scope.get("method", "")
    with span(
        method,
        {"http.request.method": method, "url.path": path},
        kind=SpanKind.SERVER,
        context=parent_context(_incoming(scope)),
    ) as current:
        try:
            yield current
        finally:
            # Known only after routing. Without a route the path is not put in the name:
            # names must stay few.
            route = getattr(scope.get("route"), "path", None)
            if route:
                current.update_name(f"{method} {route}")
                current.set_attribute("http.route", route)

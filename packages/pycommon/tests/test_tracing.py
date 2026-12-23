"""Traces: one per call across services, and nothing private in them (I7)."""

import asyncio
import json

import httpx2
import pytest
from fastapi import WebSocket
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from pycommon import tracing
from pycommon.app import create_base_app
from pycommon.log import call_id_var, request_id_var
from pycommon.settings import BaseServiceSettings, LangfuseSettings
from pycommon.testing.pytest_traces import Exported

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
PARENT = f"00-{TRACE}-00f067aa0ba902b7-01"
PHONES = ("+91 98765 43210", "9876543210", "919876543210", "+447911123456")


def _trace_id(span: object) -> str:
    return format(span.context.trace_id, "032x")  # type: ignore[attr-defined]


def test_no_phone_number_is_in_any_exported_span(exported_spans: Exported) -> None:
    for phone in PHONES:
        with tracing.span(
            f"call {phone}",
            {"note": f"ring {phone} please", "to": phone, "list": [f"a {phone}"]},
        ) as span:
            span.add_event(f"dialled {phone}", {"number": f"is {phone}"})
            span.set_status(trace.StatusCode.ERROR, f"no answer from {phone}")
        # a library's span, which records the exception with its message and traceback
        with (
            pytest.raises(ValueError, match="bad"),
            trace.get_tracer("some-library").start_as_current_span("library"),
        ):
            raise ValueError(f"bad number {phone}")
    text = exported_spans.text()
    assert len(exported_spans.spans) == 2 * len(PHONES)
    digits = "".join(c for c in text if c.isdigit())
    assert "9876543210" not in digits
    assert "447911123456" not in digits
    assert "bad number" not in text
    assert "no answer" not in text
    assert "ValueError" in text  # which error it was is kept


def test_every_span_of_a_call_carries_its_id(exported_spans: Exported) -> None:
    token = call_id_var.set(None)
    try:
        with tracing.span("call"):  # the call gets its id only after it has started
            tracing.set_call_id("0190-9876543210")
            with (
                tracing.span("turn"),
                trace.get_tracer("some-library").start_as_current_span("library"),
            ):
                pass
    finally:
        call_id_var.reset(token)
    assert len(exported_spans.spans) == 3
    for span in exported_spans.spans:  # an id that looks like a phone number stays whole
        assert span.attributes["call_id"] == "0190-9876543210"
        assert span.attributes["session.id"] == "0190-9876543210"


def test_failures_are_marked_by_type_and_interruptions_are_not_failures(
    exported_spans: Exported,
) -> None:
    with pytest.raises(KeyError), tracing.span("broken"):
        raise KeyError("secret words")

    async def interrupted() -> None:
        with tracing.span("interrupted"):
            await asyncio.sleep(10)

    async def main() -> None:
        task = asyncio.create_task(interrupted())
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(main())
    broken, stopped = exported_spans.spans
    assert broken.attributes["error.type"] == "KeyError"
    assert broken.status.status_code is trace.StatusCode.ERROR
    assert stopped.attributes["cancelled"] is True
    assert stopped.status.status_code is trace.StatusCode.UNSET
    assert "secret words" not in exported_spans.text()


def _app() -> TestClient:
    app = create_base_app(service="demo", settings=BaseServiceSettings())

    @app.get("/items/{item}")
    async def item(item: str) -> dict[str, str]:
        return tracing.outbound_headers()

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_json(tracing.outbound_headers())
        await socket.close()

    return TestClient(app)


def test_a_request_joins_the_callers_trace_and_passes_it_on(exported_spans: Exported) -> None:
    sent = {"traceparent": PARENT, "x-request-id": "r-1", "x-call-id": "c-1"}
    passed_on = _app().get("/items/7", headers=sent).json()
    [span] = exported_spans.spans
    assert (span.name, _trace_id(span)) == ("GET /items/{item}", TRACE)
    assert format(span.parent.span_id, "016x") == "00f067aa0ba902b7"
    assert span.attributes["http.response.status_code"] == 200
    assert span.attributes["call_id"] == "c-1"
    assert passed_on["x-request-id"] == "r-1"
    assert passed_on["x-call-id"] == "c-1"
    assert passed_on["traceparent"].split("-")[1] == TRACE


def test_a_websocket_takes_the_trace_from_its_address(exported_spans: Exported) -> None:
    with _app().websocket_connect(f"/ws?traceparent={PARENT}") as ws:
        ws.receive_json()
    with _app().websocket_connect("/ws?traceparent=00-junk%0d%0a-01") as ws:
        ws.receive_json()
    first, second = exported_spans.named("WS /ws")
    assert _trace_id(first) == TRACE
    assert second.parent is None
    assert "junk" not in exported_spans.text()


def test_probes_are_not_traced(exported_spans: Exported) -> None:
    _app().get("/healthz")
    _app().get("/readyz")
    assert exported_spans.spans == ()


async def test_outbound_requests_carry_the_ids(exported_spans: Exported) -> None:
    seen: list[httpx2.Headers] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers)
        return httpx2.Response(200)

    request_token, call_token = request_id_var.set("r-9"), call_id_var.set("c-9")
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler),
            event_hooks={"request": [tracing.add_outbound_headers]},
        ) as client:
            with tracing.span("work") as span:
                await client.get("http://core/x")
                trace_id = format(span.get_span_context().trace_id, "032x")
    finally:
        request_id_var.reset(request_token)
        call_id_var.reset(call_token)
    assert seen[0]["x-request-id"] == "r-9"
    assert seen[0]["x-call-id"] == "c-9"
    assert seen[0]["traceparent"].split("-")[1] == trace_id


def test_the_callers_sampling_flag_is_not_trusted() -> None:
    memory = InMemorySpanExporter()
    off: TracerProvider = tracing.build_provider("test", [memory], ratio=0.0, batch=False)
    on: TracerProvider = tracing.build_provider("test", [memory], ratio=1.0, batch=False)
    unsampled = PARENT.removesuffix("01") + "00"
    with off.get_tracer("t").start_as_current_span("no", context=tracing.parent_context(PARENT)):
        pass
    with on.get_tracer("t").start_as_current_span("yes", context=tracing.parent_context(unsampled)):
        pass
    assert [s.name for s in memory.get_finished_spans()] == ["yes"]


def test_the_calls_own_span_is_the_root_in_langfuse_only() -> None:
    def exported(*, langfuse: bool) -> list[tuple[str, bool]]:
        memory = InMemorySpanExporter()
        exporter = tracing.RedactingExporter(memory, langfuse=langfuse)
        tracer = tracing.build_provider("test", [exporter], batch=False).get_tracer("t")
        parent = tracing.parent_context(PARENT)
        with (
            tracer.start_as_current_span(
                "call", context=parent, attributes={tracing.LANGFUSE_ROOT: "call"}
            ),
            tracer.start_as_current_span("turn"),
        ):
            pass
        return [(s.name, s.parent is None) for s in memory.get_finished_spans()]

    assert exported(langfuse=True) == [("turn", False), ("call", True)]
    assert exported(langfuse=False) == [("turn", False), ("call", False)]


def test_nothing_is_exported_until_an_endpoint_is_set() -> None:
    assert tracing._exporters(BaseServiceSettings()) == []
    assert tracing._exporters(BaseServiceSettings(otel_exporter_otlp_endpoint="")) == []
    assert tracing._exporters(LangfuseSettings(langfuse_project_id="p")) == []
    both = LangfuseSettings(
        otel_exporter_otlp_endpoint="http://127.0.0.1:4318/",
        langfuse_project_id="p-1",
        langfuse_secret_key=SecretStr("not-a-real-key"),
    )
    local, langfuse = tracing._exporters(both)
    assert isinstance(local, tracing.RedactingExporter)
    assert isinstance(langfuse, tracing.RedactingExporter)
    assert local._inner._endpoint == "http://127.0.0.1:4318/v1/traces"  # type: ignore[attr-defined]
    assert (
        langfuse._inner._endpoint  # type: ignore[attr-defined]
        == "https://cloud.langfuse.com/api/public/otel/v1/traces"
    )
    assert "not-a-real-key" not in json.dumps(both.model_dump(mode="json"))

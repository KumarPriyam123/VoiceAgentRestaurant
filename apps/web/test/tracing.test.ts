import { context, SpanStatusCode, trace } from "@opentelemetry/api";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace";
import { beforeEach, describe, expect, it } from "vitest";

import { currentTraceparent, traceHeaders } from "../src/trace-context";
import { RedactingExporter, startTracing } from "../src/tracing";

const PHONE = "9876543210";
const memory = new InMemorySpanExporter();

describe("tracing", () => {
  beforeEach(() => {
    memory.reset();
  });

  it("is off until it is started", () => {
    expect(currentTraceparent()).toBeNull();
    expect(traceHeaders()).toEqual({});
  });

  it("gives the browser the trace, and lets no phone number or token out", () => {
    startTracing(new SimpleSpanProcessor({ exporter: new RedactingExporter(memory) }));
    const span = trace.getTracer("test").startSpan("GET /api/audio?token=s3cret", {
      attributes: { "http.target": `/call?token=s3cret&to=${PHONE}`, to: PHONE },
    });
    const passedOn = context.with(trace.setSpan(context.active(), span), currentTraceparent);
    expect(passedOn).toContain(span.spanContext().traceId);

    span.recordException(new Error(`no ${PHONE}`));
    span.setStatus({ code: SpanStatusCode.ERROR, message: `bad token s3cret ${PHONE}` });
    span.end();
    const [out] = memory.getFinishedSpans();
    const text = JSON.stringify([out?.name, out?.attributes, out?.status, out?.events]);
    expect(text).not.toContain("s3cret");
    expect(text).not.toContain(PHONE);
    expect(out?.attributes["http.target"]).toBe("/call");
  });
});

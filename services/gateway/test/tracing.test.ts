import { context, SpanStatusCode, trace } from "@opentelemetry/api";
import {
  InMemorySpanExporter,
  SimpleSpanProcessor,
  type ReadableSpan,
} from "@opentelemetry/sdk-trace";
import request from "supertest";
import { beforeEach, describe, expect, it } from "vitest";

import { requestContext } from "../src/context.js";
import { HttpCoreClient } from "../src/core-client.js";
import { signOrderbolWebhook } from "../src/signatures.js";
import { outboundHeaders, RedactingExporter, startTracing } from "../src/tracing.js";
import { GATEWAY_TOKEN, N8N_WEBHOOK_SECRET, makeTestGateway } from "./fakes.js";

const PHONE = "9876543210";
const TRACE_ID = "ab".repeat(16);
const TRACEPARENT = `00-${TRACE_ID}-${"cd".repeat(8)}-01`;
const CALL_ID = "c908eacf-3d0f-4347-b5f0-5253a0c1d304";

// Spans exactly as they would leave the process.
const memory = new InMemorySpanExporter();
startTracing(new SimpleSpanProcessor({ exporter: new RedactingExporter(memory) }));

const tracer = trace.getTracer("test");
const everything = (spans: ReadableSpan[]): string =>
  JSON.stringify(spans.map((s) => [s.name, s.attributes, s.status, s.events, s.links]));

beforeEach(() => {
  memory.reset();
});

describe("tracing", () => {
  it("lets no phone number out, wherever a span holds one", () => {
    const span = tracer.startSpan(`call ${PHONE}`, {
      attributes: { "url.path": `/x/+91 98765 43210`, list: [PHONE, "table 7"], n: 3 },
    });
    span.addEvent(`dialled ${PHONE}`, { to: PHONE });
    span.recordException(new Error(`no such guest: ${PHONE}`));
    span.setStatus({ code: SpanStatusCode.ERROR, message: `failed for ${PHONE}` });
    span.end();

    const spans = memory.getFinishedSpans();
    expect(spans).toHaveLength(1);
    expect(everything(spans)).not.toMatch(/9876543|98765 43210/);
    expect(spans[0]?.attributes.list).toEqual(["********10", "table 7"]);
    expect(spans[0]?.attributes.n).toBe(3);
    expect(spans[0]?.status).toEqual({ code: SpanStatusCode.ERROR });
    expect(spans[0]?.spanContext().traceId).toMatch(/^[0-9a-f]{32}$/);
  });

  it("puts a request in the caller's trace, named by its route, with the call id", async () => {
    const { app } = makeTestGateway();
    const alert = {
      event_id: "ops:x:1",
      kind: "ops_alert",
      code: "call_errors",
      text: `ring ${PHONE}`,
    };
    const raw = JSON.stringify(alert);
    await request(app)
      .post("/internal/notify")
      .set("content-type", "application/json")
      .set("x-orderbol-signature", signOrderbolWebhook(Buffer.from(raw), N8N_WEBHOOK_SECRET))
      .set("traceparent", TRACEPARENT)
      .set("x-call-id", CALL_ID)
      .send(raw)
      .expect(200);
    await request(app).get("/healthz").expect(200);
    await request(app).get(`/nothing/${PHONE}`).expect(404);

    const [notify, missing, ...rest] = memory.getFinishedSpans();
    expect(rest).toHaveLength(0); // health checks are not traced
    expect(notify?.name).toBe("POST /internal/notify");
    expect(notify?.spanContext().traceId).toBe(TRACE_ID);
    expect(notify?.attributes).toMatchObject({
      call_id: CALL_ID,
      "session.id": CALL_ID,
      "http.response.status_code": 200,
    });
    expect(missing?.name).toBe("GET");
    expect(everything(memory.getFinishedSpans())).not.toContain(PHONE);
  });

  it("passes the trace and the ids on to core", async () => {
    const sent: Headers[] = [];
    const core = new HttpCoreClient("http://core", GATEWAY_TOKEN, (_url, init) => {
      sent.push(new Headers(init?.headers));
      return Promise.resolve(new Response(JSON.stringify({ duplicate: false })));
    });
    const span = tracer.startSpan("work");
    await requestContext.run({ request_id: "req1", call_id: CALL_ID }, () =>
      context.with(trace.setSpan(context.active(), span), () => core.dedupeN8nEvent("e1")),
    );
    span.end();
    expect(sent[0]?.get("traceparent")).toContain(span.spanContext().traceId);
    expect(sent[0]?.get("x-request-id")).toBe("req1");
    expect(sent[0]?.get("x-call-id")).toBe(CALL_ID);
    expect(sent[0]?.get("authorization")).toBe(`Bearer ${GATEWAY_TOKEN}`);
    expect(outboundHeaders()).toEqual({}); // outside a request: nothing
  });
});

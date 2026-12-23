// OpenTelemetry tracing for the gateway (P12). Mirrors pycommon.tracing: spans hold names,
// ids and timings, never what anyone said, and every exporter is wrapped in the redacting
// one. Off until OTEL_EXPORTER_OTLP_ENDPOINT is set.
import {
  context,
  propagation,
  SpanKind,
  SpanStatusCode,
  trace,
  type Attributes,
  type Context,
} from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { W3CTraceContextPropagator, type ExportResult } from "@opentelemetry/core";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { resourceFromAttributes } from "@opentelemetry/resources";
import {
  BatchSpanProcessor,
  ParentBasedSampler,
  TraceIdRatioBasedSampler,
  TracerProvider,
  type ReadableSpan,
  type SpanExporter,
  type SpanProcessor,
} from "@opentelemetry/sdk-trace";
import type { RequestHandler } from "express";

import { requestContext } from "./context.js";
import { maskPhones, maskValue } from "./mask.js";

const IDS = new Set(["call_id", "session.id", "request_id"]);
const DROPPED = new Set(["exception.message", "exception.stacktrace"]);
const w3c = new W3CTraceContextPropagator();

function clean(attributes: Attributes | undefined): Attributes {
  const safe: Attributes = {};
  for (const [key, value] of Object.entries(attributes ?? {})) {
    if (DROPPED.has(key)) continue;
    safe[key] = IDS.has(key) ? value : maskValue(value, key);
  }
  return safe;
}

/** A copy of the span that is safe to send. */
export function redact(span: ReadableSpan): ReadableSpan {
  const safe: Partial<ReadableSpan> = {
    name: maskPhones(span.name),
    attributes: clean(span.attributes),
    status: { code: span.status.code }, // its message can quote input
    events: span.events.map((e) => ({
      ...e,
      name: maskPhones(e.name),
      attributes: clean(e.attributes),
    })),
  };
  return new Proxy(span, {
    get(target, key) {
      if (key in safe) return safe[key as keyof ReadableSpan];
      const value: unknown = Reflect.get(target, key, target);
      return typeof value === "function" ? (value.bind(target) as unknown) : value;
    },
  });
}

/** The only way spans leave the gateway. */
export class RedactingExporter implements SpanExporter {
  constructor(private readonly inner: SpanExporter) {}
  export(spans: ReadableSpan[], done: (result: ExportResult) => void): void {
    this.inner.export(spans.map(redact), done);
  }
  shutdown(): Promise<void> {
    return this.inner.shutdown();
  }
  async forceFlush(): Promise<void> {
    await this.inner.forceFlush?.();
  }
}

/** Turns tracing on for this process. `processor` must export through RedactingExporter. */
export function startTracing(processor: SpanProcessor, ratio = 1): TracerProvider {
  // By trace id, not by the caller's "sampled" flag, as in the Python services.
  const byId = new TraceIdRatioBasedSampler(ratio);
  const provider = new TracerProvider({
    sampler: new ParentBasedSampler({
      root: byId,
      remoteParentSampled: byId,
      remoteParentNotSampled: byId,
    }),
    resource: resourceFromAttributes({ "service.name": "orderbol-gateway" }),
    spanProcessors: [processor],
  });
  trace.setGlobalTracerProvider(provider);
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
  propagation.setGlobalPropagator(w3c);
  return provider;
}

export function configureTracing(env: {
  OTEL_EXPORTER_OTLP_ENDPOINT?: string | undefined;
  OTEL_TRACES_SAMPLER_ARG: number;
}): TracerProvider | null {
  if (!env.OTEL_EXPORTER_OTLP_ENDPOINT) return null;
  const url = `${env.OTEL_EXPORTER_OTLP_ENDPOINT.replace(/\/$/, "")}/v1/traces`;
  const exporter = new RedactingExporter(new OTLPTraceExporter({ url }));
  return startTracing(new BatchSpanProcessor({ exporter }), env.OTEL_TRACES_SAMPLER_ARG);
}

/** The parent named by a traceparent header; the current context if there is none. */
function parentOf(traceparent: string | undefined): Context {
  if (!traceparent) return context.active();
  return w3c.extract(context.active(), { traceparent }, {
    get: (carrier, key) => (carrier as Record<string, string>)[key],
    keys: (carrier) => Object.keys(carrier as Record<string, string>),
  });
}

/** One span per request, except health probes. Must run inside the request context. */
export const traceRequests: RequestHandler = (req, res, next) => {
  if (req.path === "/healthz") {
    next();
    return;
  }
  const callId = requestContext.getStore()?.call_id;
  const span = trace.getTracer("orderbol").startSpan(
    req.method,
    {
      kind: SpanKind.SERVER,
      attributes: {
        "http.request.method": req.method,
        "url.path": req.path,
        ...(callId ? { call_id: callId, "session.id": callId } : {}),
      },
    },
    parentOf(req.header("traceparent")),
  );
  res.once("close", () => {
    const route: unknown = (req.route as { path?: unknown } | undefined)?.path;
    if (typeof route === "string") {
      const full = `${req.baseUrl}${route}`;
      span.updateName(`${req.method} ${full}`);
      span.setAttribute("http.route", full);
    }
    span.setAttribute("http.response.status_code", res.statusCode);
    if (res.statusCode >= 500) span.setStatus({ code: SpanStatusCode.ERROR });
    span.end();
  });
  context.with(trace.setSpan(context.active(), span), next);
};

/** The headers that tie a request to another of our services to this one. */
export function outboundHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  w3c.inject(context.active(), headers, {
    set: (carrier, key, value) => {
      (carrier as Record<string, string>)[key] = value;
    },
  });
  const store = requestContext.getStore();
  if (store?.request_id) headers["x-request-id"] = store.request_id;
  if (store?.call_id) headers["x-call-id"] = store.call_id;
  return headers;
}

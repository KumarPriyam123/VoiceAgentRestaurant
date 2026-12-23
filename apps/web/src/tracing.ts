// OpenTelemetry tracing for the web app (P12). Next.js makes the spans; this file decides
// what may leave: see redact(). Off until OTEL_EXPORTER_OTLP_ENDPOINT is set. A guest's
// call starts its trace here: the call page hands its traceparent to the browser, which
// passes it to the voice service.
import { context, propagation, trace, type Attributes } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { W3CTraceContextPropagator, type ExportResult } from "@opentelemetry/core";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { resourceFromAttributes } from "@opentelemetry/resources";
import {
  BatchSpanProcessor,
  ParentBasedSampler,
  SamplingDecision,
  TraceIdRatioBasedSampler,
  TracerProvider,
  type ReadableSpan,
  type Sampler,
  type SamplingResult,
  type SpanExporter,
  type SpanProcessor,
} from "@opentelemetry/sdk-trace";

import { maskPhones } from "./log";

const DROPPED = new Set(["exception.message", "exception.stacktrace"]);

/** Next.js puts whole addresses in its spans; ours can hold a playback token (I10). */
function safeText(text: string): string {
  return maskPhones(text.replace(/\?\S*/g, ""));
}

function clean(attributes: Attributes | undefined): Attributes {
  return Object.fromEntries(
    Object.entries(attributes ?? {})
      .filter(([key]) => !DROPPED.has(key))
      .map(([key, value]) => [
        key,
        typeof value === "string"
          ? safeText(value)
          : Array.isArray(value)
            ? value.map((v) => (typeof v === "string" ? safeText(v) : v))
            : value,
      ]),
  ) as Attributes;
}

/** A copy of the span that is safe to send. */
export function redact(span: ReadableSpan): ReadableSpan {
  const safe: Partial<ReadableSpan> = {
    name: safeText(span.name),
    attributes: clean(span.attributes),
    status: { code: span.status.code }, // its message can quote input
    events: span.events.map((e) => ({ ...e, name: safeText(e.name), attributes: clean(e.attributes) })),
  };
  return new Proxy(span, {
    get(target, key) {
      if (key in safe) return safe[key as keyof ReadableSpan];
      const value: unknown = Reflect.get(target, key, target);
      return typeof value === "function" ? (value.bind(target) as unknown) : value;
    },
  });
}

/** The only way spans leave the web server. */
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

/** Keeps health checks, which arrive every few seconds, out of the traces. */
class NoProbes implements Sampler {
  constructor(private readonly inner: Sampler) {}
  shouldSample(...args: Parameters<Sampler["shouldSample"]>): SamplingResult {
    const target = args[4]["http.target"];
    if (typeof target === "string" && target.startsWith("/healthz")) {
      return { decision: SamplingDecision.NOT_RECORD };
    }
    return this.inner.shouldSample(...args);
  }
  toString(): string {
    return `NoProbes{${this.inner.toString()}}`;
  }
}

/** Turns tracing on for this process. `processor` must export through RedactingExporter. */
export function startTracing(processor: SpanProcessor, ratio = 1): TracerProvider {
  // By trace id, not by the caller's "sampled" flag, as in the other services.
  const byId = new NoProbes(new TraceIdRatioBasedSampler(ratio));
  const provider = new TracerProvider({
    sampler: new ParentBasedSampler({
      root: byId,
      remoteParentSampled: byId,
      remoteParentNotSampled: byId,
    }),
    resource: resourceFromAttributes({ "service.name": "orderbol-web" }),
    spanProcessors: [processor],
  });
  trace.setGlobalTracerProvider(provider);
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
  propagation.setGlobalPropagator(new W3CTraceContextPropagator());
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

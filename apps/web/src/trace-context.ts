// What request code needs from tracing; nothing here when tracing is off.
import { context, propagation } from "@opentelemetry/api";

/** Headers that tie a request to one of our services to the current trace. */
export function traceHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  propagation.inject(context.active(), headers);
  return headers;
}

/** The current trace, for the browser to pass to the voice service; null when off. */
export function currentTraceparent(): string | null {
  return traceHeaders().traceparent ?? null;
}

// Structured JSON logs: ts, level, service, msg, request_id, call_id (+ fields).
import { pino, type DestinationStream, type Logger } from "pino";

import { requestContext } from "./context.js";
import { maskPhones, maskValue } from "./mask.js";

const LEVELS: Record<string, string> = {
  DEBUG: "debug",
  INFO: "info",
  WARNING: "warn",
  ERROR: "error",
};

export function createLogger(level: string, destination?: DestinationStream): Logger {
  return pino(
    {
      level: LEVELS[level] ?? "info",
      base: { service: "gateway" },
      messageKey: "msg",
      timestamp: () => `,"ts":"${new Date().toISOString()}"`,
      formatters: {
        level: (label) => ({ level: label.toUpperCase() }),
        log: (obj) => maskValue(obj) as Record<string, unknown>,
      },
      mixin: () => {
        const ctx = requestContext.getStore();
        return { request_id: ctx?.request_id ?? null, call_id: ctx?.call_id ?? null };
      },
      hooks: {
        logMethod(args, method) {
          const masked = args.map((a) => (typeof a === "string" ? maskPhones(a) : a));
          method.apply(this, masked as Parameters<typeof method>);
        },
      },
    },
    destination,
  );
}

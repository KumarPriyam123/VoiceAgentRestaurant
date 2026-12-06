import { randomUUID } from "node:crypto";

import express, { type ErrorRequestHandler, type Express } from "express";
import type { Logger } from "pino";

import { requestContext, safeId } from "./context.js";
import type { Env } from "./env.js";

export const SERVICE = "gateway";

export function createApp(_env: Env, logger: Logger): Express {
  const app = express();
  app.disable("x-powered-by");

  // Request context + one access log line per request.
  app.use((req, res, next) => {
    const requestId = safeId(req.headers["x-request-id"]) ?? randomUUID().replaceAll("-", "");
    const callId = safeId(req.headers["x-call-id"]);
    const started = performance.now();
    res.setHeader("x-request-id", requestId);
    requestContext.run({ request_id: requestId, call_id: callId }, () => {
      res.on("finish", () => {
        logger.info(
          {
            method: req.method,
            path: req.path,
            status: res.statusCode,
            duration_ms: Math.round((performance.now() - started) * 100) / 100,
          },
          "request",
        );
      });
      next();
    });
  });

  app.get("/healthz", (_req, res) => {
    res.json({ status: "ok", service: SERVICE });
  });

  app.use((_req, res) => {
    res.status(404).json({ error: "not_found" });
  });

  const onError: ErrorRequestHandler = (err: unknown, _req, res, _next) => {
    logger.error({ err: err instanceof Error ? err.message : String(err) }, "unhandled error");
    res.status(500).json({ error: "internal_error" });
  };
  app.use(onError);

  return app;
}

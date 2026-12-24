// Authenticated staff console & live kitchen screen API (P10).
// Every route except signed audio playback verifies a short-lived staff JWT (iss, aud, exp)
// and re-checks the staff email allowlist & role. Audio playback requires a short-lived HS256
// token scoped strictly to one (call_id, track).
import { Readable } from "node:stream";
import type { ReadableStream as NodeReadableStream } from "node:stream/web";

import express, { Router } from "express";
import type { Logger } from "pino";
import { z } from "zod";

import { CoreApiError, type CoreClient } from "../core-client.js";
import type { Env } from "../env.js";
import { readLatestEvals } from "../evals-summary.js";
import type { EventsBus, OutboxEvent } from "../events-bus.js";
import {
  AuthError,
  requireStaff,
  signAudioToken,
  verifyAudioToken,
  type AudioTrack,
  type StaffRequest,
} from "../staff-auth.js";
import type { VoiceClient } from "../voice-client.js";

const uuidSchema = z.uuid();
const transitionBodySchema = z.object({
  to: z.enum(["placed", "accepted", "preparing", "ready", "completed", "cancelled"]),
  expected_version: z.number().int().min(1),
});
const availabilityBodySchema = z.object({
  available: z.boolean(),
});
const flagBodySchema = z.object({
  flagged: z.boolean(),
  note: z.string().max(500).nullable().optional(),
});

const inviteBodySchema = z.object({
  label: z.string().trim().min(1).max(80),
  calls_per_day: z.number().int().min(1).max(100).default(5),
  days: z.number().int().min(1).max(90).default(14),
});

const AUDIO_TTL_SECONDS = 300;
const SSE_KEEPALIVE_MS = 25_000;

export type StaffRouterDeps = {
  env: Env;
  logger: Logger;
  core: CoreClient;
  eventsBus: EventsBus;
  voice: VoiceClient | null;
  evalsDir: string;
  now: () => Date;
};

function forwardCoreError(err: unknown, res: express.Response, next: express.NextFunction): void {
  if (err instanceof CoreApiError) {
    res.status(err.status).json({
      error: {
        code: err.code ?? "core_error",
        message: err.message,
        details: err.details ?? {},
      },
    });
    return;
  }
  next(err);
}

function parseLastEventId(header: string | undefined, query: unknown): number | null {
  const raw = header?.trim() || (typeof query === "string" ? query.trim() : "");
  if (!raw) return null;
  if (!/^\d+$/.test(raw)) return null;
  const num = Number(raw);
  if (!Number.isSafeInteger(num) || num < 0) return null;
  return num;
}

function writeSseEvent(res: express.Response, event: OutboxEvent): void {
  res.write(`id: ${String(event.event_id)}\n`);
  res.write(`event: ${event.event_type}\n`);
  res.write(`data: ${JSON.stringify(event)}\n\n`);
}

export function createStaffRouter(deps: StaffRouterDeps): Router {
  const router = Router();
  router.use(express.json({ limit: "64kb" }));

  const anyStaff = requireStaff(deps.env, deps.now, "owner", "kitchen");
  const ownerOnly = requireStaff(deps.env, deps.now, "owner");

  // Short-lived signed URL endpoint for <audio controls src="..."> (no bearer/cookie needed).
  router.get("/calls/:id/audio/:track", async (req, res, next) => {
    try {
      const idCheck = uuidSchema.safeParse(req.params.id);
      const trackParam = req.params.track;
      if (!idCheck.success || (trackParam !== "guest" && trackParam !== "assistant")) {
        res.status(400).json({ error: { code: "invalid_request", message: "invalid call or track" } });
        return;
      }
      const track: AudioTrack = trackParam;
      const token = typeof req.query.token === "string" ? req.query.token : undefined;
      try {
        await verifyAudioToken(token, idCheck.data, track, deps.env, deps.now);
      } catch (err) {
        if (err instanceof AuthError) {
          res.status(err.status).json({ error: { code: err.code, message: err.message } });
          return;
        }
        throw err;
      }
      if (!deps.voice) {
        res.status(503).json({
          error: { code: "voice_unconfigured", message: "recording service is not configured" },
        });
        return;
      }
      const rangeHeader = req.header("range");
      const upstream = await deps.voice.fetchRecording(idCheck.data, track, rangeHeader);
      res.setHeader("Cache-Control", "private, no-store");
      if (upstream.status === 404) {
        res.status(404).json({ error: { code: "recording_not_found", message: "recording not found" } });
        return;
      }
      if (upstream.status !== 200 && upstream.status !== 206) {
        res.status(502).json({
          error: { code: "recording_unavailable", message: "failed to read recording" },
        });
        return;
      }
      res.status(upstream.status);
      res.setHeader("Content-Type", upstream.contentType);
      if (upstream.contentLength) res.setHeader("Content-Length", upstream.contentLength);
      if (upstream.contentRange) res.setHeader("Content-Range", upstream.contentRange);
      if (upstream.acceptRanges) res.setHeader("Accept-Ranges", upstream.acceptRanges);
      if (!upstream.body) {
        res.end();
        return;
      }
      Readable.fromWeb(upstream.body as unknown as NodeReadableStream).pipe(res);
    } catch (err) {
      next(err);
    }
  });

  // Invite codes of the public demo (P14)
  router.get("/invites", ownerOnly, async (_req, res, next) => {
    try {
      res.json(await deps.core.listInvites());
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  router.post("/invites", ownerOnly, async (req, res, next) => {
    try {
      const body = inviteBodySchema.safeParse(req.body);
      if (!body.success) {
        res.status(400).json({ error: { code: "invalid_request", message: "invalid invite" } });
        return;
      }
      res.setHeader("Cache-Control", "no-store");
      res.status(201).json(await deps.core.createInvite(body.data));
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  router.delete("/invites/:id", ownerOnly, async (req, res, next) => {
    try {
      const id = uuidSchema.safeParse(req.params.id);
      if (!id.success) {
        res.status(400).json({ error: { code: "invalid_request", message: "invalid invite id" } });
        return;
      }
      await deps.core.revokeInvite(id.data);
      res.json({ status: "revoked" });
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  // Identity echo for UI
  router.get("/me", anyStaff, (req, res) => {
    const staff = (req as StaffRequest).staff;
    res.json({ email: staff?.email, role: staff?.role });
  });

  // Kitchen board: orders list & resync
  router.get("/orders", anyStaff, async (req, res, next) => {
    try {
      const status = typeof req.query.status === "string" ? req.query.status : undefined;
      const since = typeof req.query.since === "string" ? req.query.since : undefined;
      const todayOnly =
        req.query.today_only === "true" || req.query.today_only === "1" ? true : undefined;
      const limitRaw = typeof req.query.limit === "string" ? Number(req.query.limit) : undefined;
      const limit =
        limitRaw !== undefined && Number.isInteger(limitRaw) && limitRaw >= 1 && limitRaw <= 500
          ? limitRaw
          : undefined;
      const data = await deps.core.listOrders({
        ...(status !== undefined ? { status } : {}),
        ...(since !== undefined ? { since } : {}),
        ...(todayOnly !== undefined ? { today_only: todayOnly } : {}),
        ...(limit !== undefined ? { limit } : {}),
      });
      res.json(data);
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  // Kitchen board: state transition with optimistic concurrency (expected_version -> 409 on stale)
  router.post("/orders/:id/transitions", anyStaff, async (req, res, next) => {
    try {
      const idCheck = uuidSchema.safeParse(req.params.id);
      if (!idCheck.success) {
        res.status(400).json({ error: { code: "invalid_order_id", message: "invalid order id" } });
        return;
      }
      const body = transitionBodySchema.safeParse(req.body);
      if (!body.success) {
        res.status(422).json({
          error: { code: "validation_error", message: "invalid transition request" },
        });
        return;
      }
      const updated = await deps.core.transitionOrder(idCheck.data, body.data);
      res.json(updated);
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  // Kitchen board: SSE stream of outbox events with Last-Event-ID gap-free replay + dedupe.
  router.get("/events", anyStaff, async (req, res, next) => {
    const afterId = parseLastEventId(req.header("last-event-id"), req.query.last_event_id);
    let closed = false;
    let replaying = afterId !== null;
    let lastSentId = afterId ?? 0;
    const buffer: OutboxEvent[] = [];
    const isClosed = (): boolean => closed;

    const deliverLive = (event: OutboxEvent): void => {
      if (isClosed()) return;
      if (replaying) {
        buffer.push(event);
        return;
      }
      if (event.event_id <= lastSentId) return;
      lastSentId = event.event_id;
      writeSseEvent(res, event);
    };

    // Subscribe BEFORE replaying so events emitted during replay are buffered, never lost.
    const unsubscribe = deps.eventsBus.subscribe(deliverLive);

    res.status(200);
    res.setHeader("Content-Type", "text/event-stream; charset=utf-8");
    res.setHeader("Cache-Control", "no-cache, no-transform");
    res.setHeader("Connection", "keep-alive");
    res.setHeader("X-Accel-Buffering", "no");
    res.flushHeaders();
    res.write(": connected\n\n");

    const keepalive = setInterval(() => {
      if (!isClosed()) res.write(": keepalive\n\n");
    }, SSE_KEEPALIVE_MS);
    keepalive.unref();

    const cleanup = (): void => {
      if (closed) return;
      closed = true;
      clearInterval(keepalive);
      unsubscribe();
    };
    req.on("close", cleanup);
    res.on("close", cleanup);

    if (afterId !== null) {
      try {
        let cursor = afterId;
        while (!isClosed()) {
          const batch = await deps.core.listEvents(cursor, 200);
          for (const event of batch.events) {
            if (event.event_id > lastSentId) {
              lastSentId = event.event_id;
              writeSseEvent(res, event);
            }
          }
          const last = batch.events.at(-1);
          if (!last || last.event_id >= batch.latest_event_id) {
            break;
          }
          cursor = last.event_id;
        }
      } catch (err) {
        deps.logger.warn(
          { err: err instanceof Error ? err.message : String(err), after_id: afterId },
          "failed to replay missed outbox events on sse reconnect",
        );
        if (!isClosed()) {
          res.write(`event: resync\ndata: ${JSON.stringify({ reason: "replay_failed" })}\n\n`);
        }
        next(err);
      }
    }

    if (!isClosed()) {
      replaying = false;
      buffer.sort((a, b) => a.event_id - b.event_id);
      for (const event of buffer) {
        if (event.event_id > lastSentId) {
          lastSentId = event.event_id;
          writeSseEvent(res, event);
        }
      }
      buffer.length = 0;
    }
  });

  // Menu management ("86" availability toggle)
  router.get("/menu", anyStaff, async (_req, res, next) => {
    try {
      res.json(await deps.core.getMenu());
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  router.patch("/menu/items/:id/availability", anyStaff, async (req, res, next) => {
    try {
      const idCheck = uuidSchema.safeParse(req.params.id);
      if (!idCheck.success) {
        res.status(400).json({ error: { code: "invalid_item_id", message: "invalid item id" } });
        return;
      }
      const body = availabilityBodySchema.safeParse(req.body);
      if (!body.success) {
        res.status(422).json({
          error: { code: "validation_error", message: "available boolean is required" },
        });
        return;
      }
      const item = await deps.core.setItemAvailability(idCheck.data, body.data.available);
      res.json(item);
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  // Owner-only: call log, transcript detail with signed audio URLs, flag-for-review, dashboard
  router.get("/calls", ownerOnly, async (req, res, next) => {
    try {
      const limitRaw = typeof req.query.limit === "string" ? Number(req.query.limit) : undefined;
      const limit =
        limitRaw !== undefined && Number.isInteger(limitRaw) && limitRaw >= 1 && limitRaw <= 500
          ? limitRaw
          : undefined;
      const pipeline =
        req.query.pipeline === "A" || req.query.pipeline === "B" || req.query.pipeline === "C"
          ? req.query.pipeline
          : undefined;
      const flagged =
        req.query.flagged === "true"
          ? true
          : req.query.flagged === "false"
            ? false
            : undefined;
      const line =
        req.query.line === "browser" || req.query.line === "phone" ? req.query.line : undefined;
      res.json(
        await deps.core.listCalls({
          ...(limit !== undefined ? { limit } : {}),
          ...(pipeline !== undefined ? { pipeline } : {}),
          ...(flagged !== undefined ? { flagged } : {}),
          ...(line !== undefined ? { line } : {}),
        }),
      );
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  router.get("/calls/:id", ownerOnly, async (req, res, next) => {
    try {
      const idCheck = uuidSchema.safeParse(req.params.id);
      if (!idCheck.success) {
        res.status(400).json({ error: { code: "invalid_call_id", message: "invalid call id" } });
        return;
      }
      const call = await deps.core.getCall(idCheck.data);
      const staff = (req as StaffRequest).staff;
      let audioUrls: { guest: string; assistant: string; expires_at: string } | null = null;
      if (call.recording_path && call.consent_played && deps.env.STAFF_JWT_SECRET) {
        const issuedBy = staff?.email ?? "owner";
        const [guest, assistant] = await Promise.all([
          signAudioToken({
            callId: call.id,
            track: "guest",
            issuedBy,
            env: deps.env,
            ttlSeconds: AUDIO_TTL_SECONDS,
            now: deps.now,
          }),
          signAudioToken({
            callId: call.id,
            track: "assistant",
            issuedBy,
            env: deps.env,
            ttlSeconds: AUDIO_TTL_SECONDS,
            now: deps.now,
          }),
        ]);
        audioUrls = {
          guest: `/api/staff/calls/${encodeURIComponent(call.id)}/audio/guest?token=${encodeURIComponent(guest.token)}`,
          assistant: `/api/staff/calls/${encodeURIComponent(call.id)}/audio/assistant?token=${encodeURIComponent(assistant.token)}`,
          expires_at: guest.expiresAt,
        };
      }
      res.json({ ...call, audio_urls: audioUrls });
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  router.patch("/calls/:id/flag", ownerOnly, async (req, res, next) => {
    try {
      const idCheck = uuidSchema.safeParse(req.params.id);
      if (!idCheck.success) {
        res.status(400).json({ error: { code: "invalid_call_id", message: "invalid call id" } });
        return;
      }
      const body = flagBodySchema.safeParse(req.body);
      if (!body.success) {
        res.status(422).json({
          error: { code: "validation_error", message: "invalid flag request" },
        });
        return;
      }
      const updated = await deps.core.flagCall(idCheck.data, {
        flagged: body.data.flagged,
        ...(body.data.note !== undefined ? { note: body.data.note } : {}),
      });
      res.json(updated);
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  router.get("/dashboard", ownerOnly, async (_req, res, next) => {
    try {
      const [summary, evals] = await Promise.all([
        deps.core.getDashboardSummary(),
        readLatestEvals(deps.evalsDir),
      ]);
      res.json({ ...summary, evals });
    } catch (err) {
      forwardCoreError(err, res, next);
    }
  });

  return router;
}

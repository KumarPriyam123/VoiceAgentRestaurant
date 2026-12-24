// What a guest's browser calls without signing in (P14): a pass for a call of the public
// demo, and the deletion of a call. The browser comes here directly, not through the web
// app, so that attempts can be counted per address.
import express, { Router, type NextFunction, type Request, type Response } from "express";
import type { Logger } from "pino";
import { z } from "zod";

import type { BotCheck } from "../bot-check.js";
import { CoreApiError, type CoreClient } from "../core-client.js";
import type { Env } from "../env.js";
import { guestOf, type RateLimiter } from "../rate-limit.js";
import type { VoiceClient } from "../voice-client.js";

const passBodySchema = z.object({
  code: z.string().min(4).max(40),
  bot_token: z.string().min(1).max(2048),
});
const callIdSchema = z.uuid();

// Attempts per address. A code itself allows a few calls a day (core counts them).
const PASS_LIMIT = { limit: 10, windowS: 600 };
const DELETE_LIMIT = { limit: 10, windowS: 3600 };

export type GuestRouterDeps = {
  env: Env;
  logger: Logger;
  core: CoreClient;
  voice: VoiceClient | null;
  limiter: RateLimiter;
  botCheck: BotCheck | null;
};

function refuse(res: Response, status: number, code: string, message: string): void {
  res.status(status).json({ error: { code, message } });
}

/** Only the site's own pages may read the answers. */
function cors(origins: ReadonlySet<string>) {
  return (req: Request, res: Response, next: NextFunction): void => {
    res.setHeader("Vary", "Origin");
    const origin = req.headers.origin;
    if (origin !== undefined && origins.has(origin)) {
      res.setHeader("Access-Control-Allow-Origin", origin);
    }
    if (req.method === "OPTIONS") {
      res.setHeader("Access-Control-Allow-Methods", "POST, DELETE");
      res.setHeader("Access-Control-Allow-Headers", "content-type");
      res.setHeader("Access-Control-Max-Age", "600");
      res.status(204).end();
      return;
    }
    next();
  };
}

export function createGuestRouter(deps: GuestRouterDeps): Router {
  const router = Router();
  const origins = new Set(deps.env.VOICE_ALLOWED_ORIGINS.split(",").map((o) => o.trim()));
  router.use(cors(origins));
  router.use(express.json({ limit: "4kb" }));

  /** False, and answered, if this address tried too often or attempts cannot be counted. */
  const allowed = async (
    req: Request,
    res: Response,
    what: string,
    { limit, windowS }: { limit: number; windowS: number },
  ): Promise<boolean> => {
    try {
      if (await deps.limiter.allow(`${what}:${guestOf(req.ip)}`, limit, windowS)) return true;
    } catch (err) {
      deps.logger.error({ err: err instanceof Error ? err.message : String(err) }, "no rate limit");
      refuse(res, 503, "UNAVAILABLE", "try again later");
      return false;
    }
    res.setHeader("Retry-After", String(windowS));
    refuse(res, 429, "TOO_MANY_ATTEMPTS", "too many attempts from this address");
    return false;
  };

  router.post("/passes", async (req, res, next) => {
    try {
      if (deps.env.DEMO_MODE !== "true" || !deps.botCheck) {
        refuse(res, 404, "NOT_FOUND", "this restaurant needs no invite");
        return;
      }
      if (!(await allowed(req, res, "pass", PASS_LIMIT))) return;
      const body = passBodySchema.safeParse(req.body);
      if (!body.success) {
        refuse(res, 400, "INVALID_REQUEST", "an invite code and a bot check are needed");
        return;
      }
      let person: boolean;
      try {
        person = await deps.botCheck.passed(body.data.bot_token);
      } catch (err) {
        deps.logger.error(
          { err: err instanceof Error ? err.message : String(err) },
          "bot check unavailable",
        );
        refuse(res, 503, "UNAVAILABLE", "try again later");
        return;
      }
      if (!person) {
        refuse(res, 403, "BOT_CHECK_FAILED", "the bot check did not pass");
        return;
      }
      const pass = await deps.core.issueDemoPass(body.data.code);
      res.setHeader("Cache-Control", "no-store");
      res.status(201).json(pass);
    } catch (err) {
      if (err instanceof CoreApiError && [403, 429, 503].includes(err.status)) {
        refuse(res, err.status, err.code ?? "UNAVAILABLE", err.message);
        return;
      }
      next(err);
    }
  });

  // The call's id is known only to the guest who made the call and to the owner.
  router.delete("/calls/:id", async (req, res, next) => {
    try {
      if (!(await allowed(req, res, "delete", DELETE_LIMIT))) return;
      const id = callIdSchema.safeParse(req.params.id);
      if (!id.success) {
        refuse(res, 400, "INVALID_CALL_ID", "this is not a call id");
        return;
      }
      const status = deps.voice ? await deps.voice.deleteCall(id.data) : 503;
      if (status === 204) res.status(204).end();
      else if (status === 404) refuse(res, 404, "CALL_NOT_FOUND", "no such call");
      else if (status === 409) refuse(res, 409, "CALL_NOT_ENDED", "the call is still going on");
      else refuse(res, 503, "UNAVAILABLE", "not deleted; try again later");
    } catch (err) {
      next(err);
    }
  });

  return router;
}

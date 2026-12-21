// Staff JWT verification, allowlist defence-in-depth, RBAC, and short-lived signed audio URLs.
import type { NextFunction, Request, RequestHandler, Response } from "express";
import { SignJWT, jwtVerify } from "jose";
import { z } from "zod";

import type { Env } from "./env.js";

export type StaffRole = "owner" | "kitchen";
export type AudioTrack = "guest" | "assistant";

export interface StaffPrincipal {
  sub: string;
  email: string;
  role: StaffRole;
}

export interface AudioTokenClaims {
  callId: string;
  track: AudioTrack;
  issuedBy: string;
}

const staffPayloadSchema = z.object({
  sub: z.string().min(1),
  email: z.email(),
  role: z.enum(["owner", "kitchen"]),
});

const audioPayloadSchema = z.object({
  sub: z.string().min(1),
  call_id: z.uuid(),
  track: z.enum(["guest", "assistant"]),
  scope: z.literal("call_audio"),
});

const AUDIO_TTL_SECONDS = 300;
const CLOCK_TOLERANCE_SECONDS = 10;

export function parseEmailAllowlist(csv: string | undefined): Set<string> {
  if (!csv) return new Set();
  return new Set(
    csv
      .split(",")
      .map((entry) => entry.trim().toLowerCase())
      .filter((entry) => entry.length > 0),
  );
}

/** Resolve configured role for an email (owner wins if listed in both). */
export function resolveStaffRole(
  email: string | null | undefined,
  env: Pick<Env, "STAFF_OWNER_EMAILS" | "STAFF_KITCHEN_EMAILS">,
): StaffRole | null {
  if (!email) return null;
  const normalized = email.trim().toLowerCase();
  if (!normalized) return null;
  if (parseEmailAllowlist(env.STAFF_OWNER_EMAILS).has(normalized)) return "owner";
  if (parseEmailAllowlist(env.STAFF_KITCHEN_EMAILS).has(normalized)) return "kitchen";
  return null;
}

function secretBytes(env: Pick<Env, "STAFF_JWT_SECRET">): Uint8Array {
  if (!env.STAFF_JWT_SECRET) {
    throw new AuthError(503, "staff_auth_unconfigured", "STAFF_JWT_SECRET is not configured");
  }
  return new TextEncoder().encode(env.STAFF_JWT_SECRET);
}

export class AuthError extends Error {
  constructor(
    public readonly status: 401 | 403 | 503,
    public readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "AuthError";
  }
}

export async function verifyStaffJwt(
  token: string,
  env: Pick<
    Env,
    "STAFF_JWT_SECRET" | "STAFF_JWT_ISSUER" | "STAFF_JWT_AUDIENCE" | "STAFF_OWNER_EMAILS" | "STAFF_KITCHEN_EMAILS"
  >,
  now: () => Date = () => new Date(),
): Promise<StaffPrincipal> {
  const secret = secretBytes(env);
  let payload: unknown;
  try {
    const verified = await jwtVerify(token, secret, {
      algorithms: ["HS256"],
      issuer: env.STAFF_JWT_ISSUER,
      audience: env.STAFF_JWT_AUDIENCE,
      currentDate: now(),
      clockTolerance: CLOCK_TOLERANCE_SECONDS,
    });
    payload = verified.payload;
  } catch {
    throw new AuthError(401, "invalid_token", "missing, invalid, or expired staff session token");
  }

  const parsed = staffPayloadSchema.safeParse(payload);
  if (!parsed.success) {
    throw new AuthError(401, "invalid_claims", "staff token claims are invalid");
  }

  const email = parsed.data.email.trim().toLowerCase();
  const allowedRole = resolveStaffRole(email, env);
  if (allowedRole === null) {
    throw new AuthError(403, "not_allowlisted", "email is not in the staff allowlist");
  }
  if (allowedRole !== parsed.data.role) {
    throw new AuthError(403, "role_mismatch", "token role does not match configured staff role");
  }
  return { sub: parsed.data.sub, email, role: allowedRole };
}

export async function signAudioToken(input: {
  callId: string;
  track: AudioTrack;
  issuedBy: string;
  env: Pick<Env, "STAFF_JWT_SECRET" | "STAFF_JWT_ISSUER" | "STAFF_JWT_AUDIENCE">;
  ttlSeconds?: number;
  now?: () => Date;
}): Promise<{ token: string; expiresAt: string }> {
  const secret = secretBytes(input.env);
  const nowSec = Math.floor((input.now?.() ?? new Date()).getTime() / 1000);
  const ttl = input.ttlSeconds ?? AUDIO_TTL_SECONDS;
  const expSec = nowSec + ttl;
  const token = await new SignJWT({
    call_id: input.callId,
    track: input.track,
    scope: "call_audio",
  })
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(input.issuedBy)
    .setIssuer(input.env.STAFF_JWT_ISSUER)
    .setAudience(`${input.env.STAFF_JWT_AUDIENCE}:audio`)
    .setIssuedAt(nowSec)
    .setExpirationTime(expSec)
    .sign(secret);
  return { token, expiresAt: new Date(expSec * 1000).toISOString() };
}

export async function verifyAudioToken(
  token: string | undefined,
  callId: string,
  track: AudioTrack,
  env: Pick<Env, "STAFF_JWT_SECRET" | "STAFF_JWT_ISSUER" | "STAFF_JWT_AUDIENCE">,
  now: () => Date = () => new Date(),
): Promise<AudioTokenClaims> {
  if (!token) {
    throw new AuthError(401, "missing_audio_token", "audio playback token is required");
  }
  const secret = secretBytes(env);
  let payload: unknown;
  try {
    const verified = await jwtVerify(token, secret, {
      algorithms: ["HS256"],
      issuer: env.STAFF_JWT_ISSUER,
      audience: `${env.STAFF_JWT_AUDIENCE}:audio`,
      currentDate: now(),
      clockTolerance: CLOCK_TOLERANCE_SECONDS,
    });
    payload = verified.payload;
  } catch {
    throw new AuthError(401, "invalid_audio_token", "audio playback token is invalid or expired");
  }
  const parsed = audioPayloadSchema.safeParse(payload);
  if (!parsed.success) {
    throw new AuthError(401, "invalid_audio_token", "audio token claims are invalid");
  }
  if (parsed.data.call_id !== callId || parsed.data.track !== track) {
    throw new AuthError(403, "audio_scope_mismatch", "audio token does not match this recording");
  }
  return {
    callId: parsed.data.call_id,
    track: parsed.data.track,
    issuedBy: parsed.data.sub,
  };
}

function bearerToken(header: string | undefined): string | undefined {
  if (!header) return undefined;
  const match = /^Bearer\s+(\S+)$/i.exec(header.trim());
  return match?.[1];
}

export interface StaffRequest extends Request {
  staff?: StaffPrincipal;
}

export function requireStaff(
  env: Env,
  now: () => Date,
  ...allowedRoles: StaffRole[]
): RequestHandler {
  const allowed = new Set<StaffRole>(allowedRoles);
  return async (req: Request, res: Response, next: NextFunction): Promise<void> => {
    const token = bearerToken(req.header("authorization"));
    if (!token) {
      res.status(401).json({ error: { code: "unauthorized", message: "missing bearer token" } });
      return;
    }
    try {
      const principal = await verifyStaffJwt(token, env, now);
      if (allowed.size > 0 && !allowed.has(principal.role)) {
        res.status(403).json({
          error: { code: "forbidden", message: "insufficient role for this route" },
        });
        return;
      }
      (req as StaffRequest).staff = principal;
      next();
    } catch (err) {
      if (err instanceof AuthError) {
        res.status(err.status).json({ error: { code: err.code, message: err.message } });
        return;
      }
      next(err);
    }
  };
}

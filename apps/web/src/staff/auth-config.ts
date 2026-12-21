// Pure Auth.js / RBAC / JWT helpers (unit-testable without Next.js runtime).
import { SignJWT } from "jose";

import type { Env } from "@/env";

export type StaffRole = "owner" | "kitchen";

export type StaffAuthEnv = Pick<
  Env,
  | "STAFF_JWT_SECRET"
  | "STAFF_JWT_ISSUER"
  | "STAFF_JWT_AUDIENCE"
  | "STAFF_OWNER_EMAILS"
  | "STAFF_KITCHEN_EMAILS"
>;

export function parseAllowlist(csv: string | undefined): Set<string> {
  if (!csv) return new Set();
  return new Set(
    csv
      .split(",")
      .map((entry) => entry.trim().toLowerCase())
      .filter((entry) => entry.length > 0),
  );
}

/** Resolve role from configured allowlists (`owner` wins if listed in both). */
export function resolveRole(
  email: string | null | undefined,
  env: Pick<Env, "STAFF_OWNER_EMAILS" | "STAFF_KITCHEN_EMAILS">,
): StaffRole | null {
  if (!email) return null;
  const normalized = email.trim().toLowerCase();
  if (!normalized) return null;
  if (parseAllowlist(env.STAFF_OWNER_EMAILS).has(normalized)) return "owner";
  if (parseAllowlist(env.STAFF_KITCHEN_EMAILS).has(normalized)) return "kitchen";
  return null;
}

export function isAllowedGoogleProfile(
  profile: { email?: string | null; email_verified?: boolean | null } | undefined,
  env: Pick<Env, "STAFF_OWNER_EMAILS" | "STAFF_KITCHEN_EMAILS">,
): boolean {
  if (!profile?.email || profile.email_verified !== true) return false;
  return resolveRole(profile.email, env) !== null;
}

export async function signStaffJwt(
  principal: { sub: string; email: string; role: StaffRole },
  env: StaffAuthEnv,
  opts: { ttlSeconds?: number; now?: () => Date } = {},
): Promise<string> {
  if (!env.STAFF_JWT_SECRET) {
    throw new Error("STAFF_JWT_SECRET is not configured");
  }
  const secret = new TextEncoder().encode(env.STAFF_JWT_SECRET);
  const nowSec = Math.floor((opts.now?.() ?? new Date()).getTime() / 1000);
  const ttl = opts.ttlSeconds ?? 300;
  return new SignJWT({
    email: principal.email.trim().toLowerCase(),
    role: principal.role,
  })
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(principal.sub)
    .setIssuer(env.STAFF_JWT_ISSUER)
    .setAudience(env.STAFF_JWT_AUDIENCE)
    .setIssuedAt(nowSec)
    .setExpirationTime(nowSec + ttl)
    .sign(secret);
}

export function authorizeStaffAccess(
  sessionUser: { email?: string | null; role?: StaffRole | null } | null | undefined,
  env: Pick<Env, "STAFF_OWNER_EMAILS" | "STAFF_KITCHEN_EMAILS">,
  allowedRoles: readonly StaffRole[],
): { ok: true; email: string; role: StaffRole } | { ok: false; status: 401 | 403; code: string } {
  if (!sessionUser?.email) {
    return { ok: false, status: 401, code: "unauthorized" };
  }
  const role = resolveRole(sessionUser.email, env);
  if (!role) {
    return { ok: false, status: 403, code: "not_allowlisted" };
  }
  if (!allowedRoles.includes(role)) {
    return { ok: false, status: 403, code: "forbidden" };
  }
  return { ok: true, email: sessionUser.email.trim().toLowerCase(), role };
}

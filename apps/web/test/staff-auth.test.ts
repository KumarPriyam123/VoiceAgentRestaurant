import { jwtVerify } from "jose";
import { describe, expect, it } from "vitest";

import {
  authorizeStaffAccess,
  isAllowedGoogleProfile,
  parseAllowlist,
  resolveRole,
  signStaffJwt,
} from "../src/staff/auth-config";

const ENV = {
  STAFF_JWT_SECRET: "s".repeat(48),
  STAFF_JWT_ISSUER: "orderbol-web",
  STAFF_JWT_AUDIENCE: "orderbol-gateway",
  STAFF_OWNER_EMAILS: " Owner@Chulha.Example , second@chulha.example ",
  STAFF_KITCHEN_EMAILS: "chef@chulha.example",
};

describe("web staff auth config and JWT signing", () => {
  it("parses case-insensitive allowlists and prioritizes owner role", () => {
    expect([...parseAllowlist(ENV.STAFF_OWNER_EMAILS)]).toEqual([
      "owner@chulha.example",
      "second@chulha.example",
    ]);
    expect(resolveRole("OWNER@chulha.example", ENV)).toBe("owner");
    expect(resolveRole("chef@chulha.example", ENV)).toBe("kitchen");
    expect(resolveRole("outsider@example.com", ENV)).toBeNull();
    expect(
      resolveRole("chef@chulha.example", {
        STAFF_OWNER_EMAILS: "chef@chulha.example",
        STAFF_KITCHEN_EMAILS: "chef@chulha.example",
      }),
    ).toBe("owner");
  });

  it("rejects unverified Google emails and non-allowlisted accounts", () => {
    expect(isAllowedGoogleProfile({ email: "owner@chulha.example", email_verified: true }, ENV)).toBe(true);
    expect(isAllowedGoogleProfile({ email: "owner@chulha.example", email_verified: false }, ENV)).toBe(false);
    expect(isAllowedGoogleProfile({ email: "stranger@example.com", email_verified: true }, ENV)).toBe(false);
    expect(isAllowedGoogleProfile(undefined, ENV)).toBe(false);
  });

  it("enforces authentication, allowlist, and role checks", () => {
    expect(authorizeStaffAccess(null, ENV, ["kitchen", "owner"])).toEqual({
      ok: false,
      status: 401,
      code: "unauthorized",
    });
    expect(
      authorizeStaffAccess({ email: "stranger@example.com", role: "owner" }, ENV, ["owner"]),
    ).toEqual({ ok: false, status: 403, code: "not_allowlisted" });
    expect(
      authorizeStaffAccess({ email: "chef@chulha.example", role: "kitchen" }, ENV, ["owner"]),
    ).toEqual({ ok: false, status: 403, code: "forbidden" });
    expect(
      authorizeStaffAccess({ email: "chef@chulha.example", role: "kitchen" }, ENV, ["owner", "kitchen"]),
    ).toEqual({ ok: true, email: "chef@chulha.example", role: "kitchen" });
  });

  it("mints HS256 JWTs with issuer, audience, expiry, email, and role", async () => {
    const now = new Date("2026-12-21T10:00:00Z");
    const token = await signStaffJwt(
      { sub: "owner@chulha.example", email: "OWNER@chulha.example", role: "owner" },
      ENV,
      { ttlSeconds: 300, now: () => now },
    );
    const { payload } = await jwtVerify(token, new TextEncoder().encode(ENV.STAFF_JWT_SECRET), {
      algorithms: ["HS256"],
      issuer: "orderbol-web",
      audience: "orderbol-gateway",
      currentDate: now,
    });
    expect(payload.email).toBe("owner@chulha.example");
    expect(payload.role).toBe("owner");
    expect(payload.exp).toBe(Math.floor(now.getTime() / 1000) + 300);
  });
});

// Server-only session guards and gateway JWT minting for App Router pages & Route Handlers.
import { redirect } from "next/navigation";
import { NextResponse } from "next/server";

import { loadEnv } from "@/env";
import { authorizeStaffAccess, signStaffJwt, type StaffRole } from "@/staff/auth-config";

import { auth } from "../../auth";

export type AuthorizedStaff = {
  email: string;
  role: StaffRole;
  jwt: string;
};

/** For Route Handlers: returns authorized staff + short-lived gateway JWT, or a 401/403 response. */
export async function requireStaffApi(
  allowedRoles: readonly StaffRole[],
): Promise<AuthorizedStaff | NextResponse> {
  const env = loadEnv();
  if (!env.AUTH_SECRET || !env.STAFF_JWT_SECRET) {
    return NextResponse.json(
      { error: { code: "staff_auth_unconfigured", message: "Staff authentication is not configured" } },
      { status: 503 },
    );
  }
  const session = await auth();
  const check = authorizeStaffAccess(session?.user ?? null, env, allowedRoles);
  if (!check.ok) {
    return NextResponse.json(
      {
        error: {
          code: check.code,
          message:
            check.status === 401 ? "Sign in required" : "Your account is not authorized for this page",
        },
      },
      { status: check.status },
    );
  }
  const jwt = await signStaffJwt({ sub: check.email, email: check.email, role: check.role }, env, {
    ttlSeconds: 300,
  });
  return { email: check.email, role: check.role, jwt };
}

/** For Server Components: redirects unauthenticated visitors to sign-in. */
export async function requireStaffPage(
  allowedRoles: readonly StaffRole[],
): Promise<{ email: string; role: StaffRole } | { forbidden: true; email: string; role: StaffRole | null }> {
  const env = loadEnv();
  const session = env.AUTH_SECRET ? await auth() : null;
  if (!session?.user?.email) {
    redirect("/staff/signin");
  }
  const check = authorizeStaffAccess(session.user, env, allowedRoles);
  if (!check.ok) {
    return {
      forbidden: true,
      email: session.user.email,
      role: session.user.role ?? null,
    };
  }
  return { email: check.email, role: check.role };
}

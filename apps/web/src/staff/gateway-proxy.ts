// Server-side BFF proxy forwarding authenticated staff requests to services/gateway.
import { NextResponse } from "next/server";

import { loadEnv } from "@/env";
import { requireStaffApi } from "@/staff/session";
import type { StaffRole } from "@/staff/auth-config";
import { traceHeaders } from "@/trace-context";

export async function proxyStaffJson(input: {
  roles: readonly StaffRole[];
  method: "GET" | "POST" | "PATCH" | "DELETE";
  path: string;
  body?: unknown;
  search?: string;
}): Promise<NextResponse> {
  const auth = await requireStaffApi(input.roles);
  if (auth instanceof NextResponse) return auth;
  const env = loadEnv();
  const base = env.GATEWAY_URL.replace(/\/$/, "");
  const headers: Record<string, string> = {
    ...traceHeaders(),
    authorization: `Bearer ${auth.jwt}`,
  };
  let encodedBody: string | undefined;
  if (input.body !== undefined) {
    headers["content-type"] = "application/json";
    encodedBody = JSON.stringify(input.body);
  }
  const upstream = await fetch(`${base}${input.path}${input.search ?? ""}`, {
    method: input.method,
    headers,
    body: encodedBody,
    cache: "no-store",
  });
  const text = await upstream.text();
  return new NextResponse(text, {
    status: upstream.status,
    headers: {
      "content-type": upstream.headers.get("content-type") ?? "application/json",
      "cache-control": "private, no-store",
    },
  });
}

import { NextResponse, type NextRequest } from "next/server";

import { loadEnv } from "@/env";
import { requireStaffApi } from "@/staff/session";
import { traceHeaders } from "@/trace-context";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  const auth = await requireStaffApi(["owner", "kitchen"]);
  if (auth instanceof NextResponse) return auth;

  const env = loadEnv();
  const base = env.GATEWAY_URL.replace(/\/$/, "");
  const headers: Record<string, string> = {
    ...traceHeaders(),
    authorization: `Bearer ${auth.jwt}`,
    accept: "text/event-stream",
  };
  const lastEventId = request.headers.get("last-event-id");
  if (lastEventId) headers["last-event-id"] = lastEventId;

  const upstream = await fetch(`${base}/staff/events${request.nextUrl.search}`, {
    method: "GET",
    headers,
    cache: "no-store",
    signal: request.signal,
  });

  if (!upstream.ok || !upstream.body) {
    return new NextResponse(await upstream.text(), {
      status: upstream.status || 502,
      headers: { "content-type": "application/json", "cache-control": "private, no-store" },
    });
  }

  return new NextResponse(upstream.body, {
    status: 200,
    headers: {
      "content-type": "text/event-stream; charset=utf-8",
      "cache-control": "no-cache, no-transform",
      connection: "keep-alive",
      "x-accel-buffering": "no",
    },
  });
}

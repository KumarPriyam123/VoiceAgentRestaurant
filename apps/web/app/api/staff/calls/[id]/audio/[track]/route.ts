import { NextResponse, type NextRequest } from "next/server";

import { loadEnv } from "@/env";
import { traceHeaders } from "@/trace-context";

type Context = { params: Promise<{ id: string; track: string }> };

// Streams a consented call track using the gateway's short-lived signed ?token=.
// Authorization is enforced cryptographically by the gateway (call_id, track, exp, iss, aud).
export async function GET(request: NextRequest, context: Context) {
  const { id, track } = await context.params;
  const token = request.nextUrl.searchParams.get("token");
  if (!token) {
    return NextResponse.json(
      { error: { code: "missing_audio_token", message: "audio playback token is required" } },
      { status: 401 },
    );
  }
  const env = loadEnv();
  const base = env.GATEWAY_URL.replace(/\/$/, "");
  const headers: Record<string, string> = traceHeaders();
  const range = request.headers.get("range");
  if (range) headers.range = range;

  const upstream = await fetch(
    `${base}/staff/calls/${encodeURIComponent(id)}/audio/${encodeURIComponent(track)}?token=${encodeURIComponent(token)}`,
    { method: "GET", headers, cache: "no-store" },
  );

  const outHeaders = new Headers();
  outHeaders.set("cache-control", "private, no-store");
  for (const h of ["content-type", "content-length", "content-range", "accept-ranges"]) {
    const val = upstream.headers.get(h);
    if (val) outHeaders.set(h, val);
  }
  return new NextResponse(upstream.body, { status: upstream.status, headers: outHeaders });
}

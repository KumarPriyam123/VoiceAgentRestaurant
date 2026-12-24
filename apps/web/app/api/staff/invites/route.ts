import type { NextRequest } from "next/server";

import { proxyStaffJson } from "@/staff/gateway-proxy";

const INVITES = { roles: ["owner"], path: "/staff/invites" } as const;

export async function GET() {
  return proxyStaffJson({ ...INVITES, method: "GET" });
}

export async function POST(request: NextRequest) {
  const body: unknown = await request.json();
  return proxyStaffJson({ ...INVITES, method: "POST", body });
}

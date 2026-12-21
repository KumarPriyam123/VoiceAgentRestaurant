import type { NextRequest } from "next/server";

import { proxyStaffJson } from "@/staff/gateway-proxy";

type Context = { params: Promise<{ id: string }> };

export async function GET(_request: NextRequest, context: Context) {
  const { id } = await context.params;
  return proxyStaffJson({
    roles: ["owner"],
    method: "GET",
    path: `/staff/calls/${encodeURIComponent(id)}`,
  });
}

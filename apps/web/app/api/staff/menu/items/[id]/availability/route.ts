import type { NextRequest } from "next/server";

import { proxyStaffJson } from "@/staff/gateway-proxy";

type Context = { params: Promise<{ id: string }> };

export async function PATCH(request: NextRequest, context: Context) {
  const { id } = await context.params;
  const body: unknown = await request.json();
  return proxyStaffJson({
    roles: ["owner", "kitchen"],
    method: "PATCH",
    path: `/staff/menu/items/${encodeURIComponent(id)}/availability`,
    body,
  });
}

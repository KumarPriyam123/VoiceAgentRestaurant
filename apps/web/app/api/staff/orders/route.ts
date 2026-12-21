import type { NextRequest } from "next/server";

import { proxyStaffJson } from "@/staff/gateway-proxy";

export async function GET(request: NextRequest) {
  return proxyStaffJson({
    roles: ["owner", "kitchen"],
    method: "GET",
    path: "/staff/orders",
    search: request.nextUrl.search,
  });
}

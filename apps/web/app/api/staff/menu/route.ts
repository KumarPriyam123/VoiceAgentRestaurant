import { proxyStaffJson } from "@/staff/gateway-proxy";

export async function GET() {
  return proxyStaffJson({
    roles: ["owner", "kitchen"],
    method: "GET",
    path: "/staff/menu",
  });
}

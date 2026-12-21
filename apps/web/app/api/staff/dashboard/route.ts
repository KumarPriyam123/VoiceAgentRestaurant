import { proxyStaffJson } from "@/staff/gateway-proxy";

export async function GET() {
  return proxyStaffJson({
    roles: ["owner"],
    method: "GET",
    path: "/staff/dashboard",
  });
}

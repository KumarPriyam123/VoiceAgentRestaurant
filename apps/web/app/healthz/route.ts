import { log } from "@/log";
import { REQUEST_ID_HEADER } from "@/request-id";

export const dynamic = "force-dynamic";

export function GET(request: Request): Response {
  log("DEBUG", "healthz", { request_id: request.headers.get(REQUEST_ID_HEADER) });
  return Response.json({ status: "ok", service: "web" });
}

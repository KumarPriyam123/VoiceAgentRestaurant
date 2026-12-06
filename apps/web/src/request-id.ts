export const REQUEST_ID_HEADER = "x-request-id";
const SAFE_ID = /^[A-Za-z0-9._:-]{1,128}$/;

/** Keep a caller-supplied id only if it looks like an opaque id; otherwise mint one. */
export function resolveRequestId(incoming: string | null): string {
  if (incoming && SAFE_ID.test(incoming)) return incoming;
  return crypto.randomUUID().replaceAll("-", "");
}

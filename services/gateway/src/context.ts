import { AsyncLocalStorage } from "node:async_hooks";

export interface RequestContext {
  request_id: string;
  call_id: string | null;
}

export const requestContext = new AsyncLocalStorage<RequestContext>();

const SAFE_ID = /^[A-Za-z0-9._:-]{1,128}$/;

/** Accept a caller-supplied id only if it looks like an opaque id. */
export function safeId(value: string | string[] | undefined): string | null {
  if (typeof value !== "string") return null;
  return SAFE_ID.test(value) ? value : null;
}

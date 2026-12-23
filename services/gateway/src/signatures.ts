// Webhook HMAC-SHA256 verification on exact raw request body bytes (I8).
import { createHmac, timingSafeEqual } from "node:crypto";

const HEX_64 = /^[0-9a-f]{64}$/i;

function timingSafeHexEqual(receivedHex: string, expectedHex: string): boolean {
  if (!HEX_64.test(receivedHex) || !HEX_64.test(expectedHex)) return false;
  const a = Buffer.from(receivedHex.toLowerCase(), "hex");
  const b = Buffer.from(expectedHex.toLowerCase(), "hex");
  return a.length === b.length && timingSafeEqual(a, b);
}

/** Verify Meta's ``X-Hub-Signature-256: sha256=<hex>`` over the raw request body. */
export function verifyMetaSignature(
  rawBody: Buffer,
  header: string | undefined,
  appSecret: string,
): boolean {
  if (!header || !appSecret || !header.startsWith("sha256=")) return false;
  const received = header.slice("sha256=".length);
  const expected = createHmac("sha256", appSecret).update(rawBody).digest("hex");
  return timingSafeHexEqual(received, expected);
}

/** Verify Razorpay's ``X-Razorpay-Signature: <hex>`` over the raw request body. */
export function verifyRazorpaySignature(
  rawBody: Buffer,
  header: string | undefined,
  webhookSecret: string,
): boolean {
  if (!header || !webhookSecret) return false;
  const expected = createHmac("sha256", webhookSecret).update(rawBody).digest("hex");
  return timingSafeHexEqual(header.trim(), expected);
}

/** Constant-time string comparison for bearer tokens and webhook verify tokens. */
export function timingSafeTokenEqual(a: string | undefined, b: string | undefined): boolean {
  if (!a || !b) return false;
  const ba = Buffer.from(a, "utf8");
  const bb = Buffer.from(b, "utf8");
  return ba.length === bb.length && timingSafeEqual(ba, bb);
}

/** Sign raw bytes with ``sha256=<hex>`` for OrderBol <-> n8n webhooks (I8). */
export function signOrderbolWebhook(rawBody: Buffer, secret: string): string {
  const digest = createHmac("sha256", secret).update(rawBody).digest("hex");
  return `sha256=${digest}`;
}

/** Verify ``X-OrderBol-Signature: sha256=<hex>`` over the exact raw request body (I8). */
export function verifyOrderbolSignature(
  rawBody: Buffer,
  header: string | undefined,
  secret: string,
): boolean {
  if (!header || !secret || !header.startsWith("sha256=")) return false;
  const received = header.slice("sha256=".length);
  const expected = createHmac("sha256", secret).update(rawBody).digest("hex");
  return timingSafeHexEqual(received, expected);
}

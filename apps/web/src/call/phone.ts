// Client-side WhatsApp phone validation for the web call page (P09, I7).
// Mirrors core's normalize_phone: accepts 10-digit Indian mobile numbers or E.164.
const INDIAN_10 = /^[6-9]\d{9}$/;
const E164_DIGITS = /^[1-9]\d{10,14}$/;

/**
 * What the guest agrees to by ticking the box. It must name every WhatsApp message the
 * gateway sends; the voice flow says the same (services/agent, text.py).
 */
export const WHATSAPP_CONSENT_TEXT =
  "Send my order confirmation, order updates and test-mode payment link on WhatsApp (stored encrypted).";

/** Return normalized digits (e.g. "919876543210") or null if invalid. */
export function normalizeWhatsappPhone(raw: string): string | null {
  const cleaned = raw.trim();
  if (!cleaned) return null;
  const hasPlus = cleaned.startsWith("+");
  const digits = (hasPlus ? cleaned.slice(1) : cleaned).replace(/[\s().-]+/g, "");
  if (!/^\d+$/.test(digits)) return null;
  if (!hasPlus) {
    if (digits.length === 10 && INDIAN_10.test(digits)) return `91${digits}`;
    if (digits.length === 11 && digits.startsWith("0") && INDIAN_10.test(digits.slice(1))) {
      return `91${digits.slice(1)}`;
    }
  }
  if (digits.length === 12 && digits.startsWith("91") && INDIAN_10.test(digits.slice(2))) {
    return digits;
  }
  if (E164_DIGITS.test(digits)) return digits;
  return null;
}

/** True only when the phone is valid AND the explicit consent checkbox is checked. */
export function canSubmitWhatsappContact(raw: string, consentChecked: boolean): boolean {
  return consentChecked && normalizeWhatsappPhone(raw) !== null;
}

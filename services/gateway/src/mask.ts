// Phone-number masking for logs (I7). Mirrors pycommon.log.mask_phones.
const PHONE_RE =
  /(?<![\w+])(?:(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}|\+\d{1,3}[\s-]?\d{6,12})(?!\w)/g;

export function maskPhones(text: string): string {
  return text.replace(PHONE_RE, (match) => {
    const digits = match.replace(/\D/g, "");
    return "*".repeat(digits.length - 2) + digits.slice(-2);
  });
}

const UNMASKED_KEYS = new Set(["request_id", "call_id"]);
const PHONE_KEYS = new Set([
  "phone",
  "from",
  "to",
  "contact",
  "wa_id",
  "recipient_id",
  "customer_contact",
]);

function maskPhoneField(value: string): string {
  const digits = value.replace(/\D/g, "");
  if (digits.length >= 7) {
    return "*".repeat(digits.length - 2) + digits.slice(-2);
  }
  return maskPhones(value);
}

export function maskValue(value: unknown, key?: string): unknown {
  if (key !== undefined && UNMASKED_KEYS.has(key)) return value;
  if (typeof value === "string") {
    if (key !== undefined && PHONE_KEYS.has(key.toLowerCase())) {
      return maskPhoneField(value);
    }
    return maskPhones(value);
  }
  if (Array.isArray(value)) return value.map((v) => maskValue(v));
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, maskValue(v, k)]));
  }
  return value;
}

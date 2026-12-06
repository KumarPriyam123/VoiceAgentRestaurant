// Minimal JSON logger for server code (route handlers, proxy).
const LEVELS = { DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40 } as const;
type Level = keyof typeof LEVELS;

const PHONE_RE =
  /(?<![\w+])(?:(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}|\+\d{1,3}[\s-]?\d{6,12})(?!\w)/g;

export function maskPhones(text: string): string {
  return text.replace(PHONE_RE, (m) => {
    const digits = m.replace(/\D/g, "");
    return "*".repeat(digits.length - 2) + digits.slice(-2);
  });
}

export function logLine(
  level: Level,
  msg: string,
  fields: { request_id?: string | null; call_id?: string | null; [k: string]: unknown } = {},
): string {
  const { request_id = null, call_id = null, ...rest } = fields;
  const masked = JSON.parse(maskPhones(JSON.stringify(rest))) as Record<string, unknown>;
  return JSON.stringify({
    ts: new Date().toISOString(),
    level,
    service: "web",
    msg: maskPhones(msg),
    request_id,
    call_id,
    ...masked,
  });
}

export function log(level: Level, msg: string, fields?: Parameters<typeof logLine>[2]): void {
  const threshold = (process.env.LOG_LEVEL ?? "INFO") as Level;
  if (LEVELS[level] < (LEVELS[threshold] ?? LEVELS.INFO)) return;
  process.stdout.write(`${logLine(level, msg, fields)}\n`);
}

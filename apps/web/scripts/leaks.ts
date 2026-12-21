// What must never reach a browser: values of secret settings, and anything shaped like a
// provider key.

const SECRET_NAME = /(KEY|TOKEN|SECRET|PASSWORD|DATABASE_URL)/;
const KEY_SHAPES = [/\bsk-[A-Za-z0-9_-]{16,}/, /\brzp_(?:live|test)_[A-Za-z0-9]{8,}/, /\bBearer [A-Za-z0-9._-]{16,}/];

/** Every secret setting in .env.example, each with a made-up value to look for. */
export function canaries(envExample: string): Record<string, string> {
  const names = envExample
    .split(/\r?\n/)
    .map((line) => /^([A-Z][A-Z0-9_]*)=/.exec(line)?.[1])
    .filter((name): name is string => name !== undefined && SECRET_NAME.test(name));
  return Object.fromEntries(names.map((name) => [name, `canary-${name.toLowerCase()}-9f3c1b7e0123456789ab`]));
}

/** What leaked into `text`, by name or pattern. Never the value itself. */
export function findLeaks(text: string, planted: Record<string, string>): string[] {
  const named = Object.entries(planted)
    .filter(([, value]) => text.includes(value))
    .map(([name]) => name);
  const shaped = KEY_SHAPES.filter((shape) => shape.test(text)).map((shape) => String(shape));
  return [...named, ...shaped];
}

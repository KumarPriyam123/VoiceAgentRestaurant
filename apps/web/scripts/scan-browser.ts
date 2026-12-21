// Builds the app and starts it with a made-up value in every secret setting, then looks
// for those values in all a browser can get: the static files and the rendered pages.
import { spawn, spawnSync } from "node:child_process";
import { cpSync, readdirSync, readFileSync } from "node:fs";
import { createServer } from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { canaries, findLeaks } from "./leaks";

const web = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const root = path.join(web, "../..");
const PAGES = ["/", "/call", "/call?table=3&pipeline=b&script=V01", "/staff/signin"];
const REDIRECT_PAGES = ["/kitchen", "/kitchen/menu", "/owner", "/owner/calls"];

const planted = canaries(readFileSync(path.join(root, ".env.example"), "utf8"));
if (!planted.OPENAI_API_KEY) throw new Error("OPENAI_API_KEY is not in .env.example");
const env = { ...process.env, ...planted, NODE_ENV: "production", NEXT_TELEMETRY_DISABLED: "1" } as NodeJS.ProcessEnv;

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      server.close(() => (address && typeof address === "object" ? resolve(address.port) : reject(new Error("no port"))));
    });
  });
}

async function fetchPages(): Promise<[string, string][]> {
  const port = await freePort();
  const standalone = path.join(web, ".next/standalone/apps/web");
  cpSync(path.join(web, ".next/static"), path.join(standalone, ".next/static"), { recursive: true });
  const server = spawn(process.execPath, [path.join(standalone, "server.js")], {
    env: { ...env, PORT: String(port), HOSTNAME: "127.0.0.1" },
    stdio: "ignore",
  });
  try {
    const pages: [string, string][] = [];
    for (const page of PAGES) {
      const response = await get(`http://127.0.0.1:${port}${page}`);
      if (!response.ok) throw new Error(`${page} answered ${response.status}`);
      const headers = JSON.stringify([...response.headers]);
      pages.push([page, `${headers}\n${await response.text()}`]);
    }
    for (const page of REDIRECT_PAGES) {
      const response = await get(`http://127.0.0.1:${port}${page}`, "manual");
      if (response.status < 300 || response.status >= 400) {
        throw new Error(`${page} should redirect when unauthenticated, got ${response.status}`);
      }
      const headers = JSON.stringify([...response.headers]);
      pages.push([page, `${headers}\n${await response.text()}`]);
    }
    return pages;
  } finally {
    server.kill();
  }
}

async function get(url: string, redirect: RequestRedirect = "follow"): Promise<Response> {
  for (let attempt = 1; ; attempt++) {
    try {
      return await fetch(url, { redirect });
    } catch (error) {
      if (attempt >= 60) throw error; // the server is still starting
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
  }
}

const nextBin = path.join(web, "node_modules/next/dist/bin/next");
const build = spawnSync(process.execPath, [nextBin, "build"], { cwd: web, env, encoding: "utf8" });
if (build.status !== 0) {
  process.stderr.write(`${build.stdout}\n${build.stderr}\n`);
  throw new Error("next build failed");
}
const files = readdirSync(path.join(web, ".next/static"), { recursive: true, withFileTypes: true })
  .filter((entry) => entry.isFile())
  .map((entry) => path.join(entry.parentPath, entry.name));
const scripts = files.filter((file) => file.endsWith(".js"));
const sources: [string, string][] = [
  ...files.map((file): [string, string] => [path.relative(web, file), readFileSync(file, "latin1")]),
  ...(await fetchPages()),
];
// Prove that the files scanned are the call page's: an empty scan finds nothing either.
if (!scripts.some((file) => readFileSync(file, "utf8").includes("/ws/realtime"))) {
  throw new Error("the call page's script was not found in the build");
}
const leaks = sources.flatMap(([name, text]) => findLeaks(text, planted).map((leak) => `${name}: ${leak}`));
if (leaks.length) {
  process.stderr.write(`secrets would reach the browser:\n  ${leaks.join("\n  ")}\n`);
  process.exit(1);
}
process.stdout.write(
  `no secret in ${files.length} static files and ${PAGES.length} pages (${Object.keys(planted).length} settings checked)\n`,
);

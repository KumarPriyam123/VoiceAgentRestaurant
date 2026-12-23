// Next.js calls register() once when a server instance starts.
// https://nextjs.org/docs/app/guides/open-telemetry
export async function register(): Promise<void> {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    const [{ configureTracing }, { loadEnv }] = await Promise.all([
      import("@/tracing"),
      import("@/env"),
    ]);
    configureTracing(loadEnv());
  }
}

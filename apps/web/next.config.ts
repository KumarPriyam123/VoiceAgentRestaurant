import path from "node:path";
import { fileURLToPath } from "node:url";

import type { NextConfig } from "next";

const here = path.dirname(fileURLToPath(import.meta.url));

const nextConfig: NextConfig = {
  // Self-contained server bundle for the Docker image.
  output: "standalone",
  // Trace files from the monorepo root so workspace dependencies are included.
  outputFileTracingRoot: path.join(here, "../.."),
  poweredByHeader: false,
  reactStrictMode: true,
};

export default nextConfig;

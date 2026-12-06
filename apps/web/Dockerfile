# syntax=docker/dockerfile:1
# OrderBol web app (Next.js standalone). Build from the repo root:
#   docker build -f apps/web/Dockerfile -t orderbol-web .

FROM node:24.23.0-bookworm-slim AS base
ENV PNPM_HOME=/pnpm     PATH=/pnpm:$PATH     COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable && corepack prepare pnpm@11.10.0 --activate
WORKDIR /repo
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY services/gateway/package.json services/gateway/package.json
COPY apps/web/package.json apps/web/package.json

FROM base AS build
ENV NEXT_TELEMETRY_DISABLED=1
RUN --mount=type=cache,id=pnpm,target=/pnpm/store     pnpm install --frozen-lockfile --filter @orderbol/web
COPY apps/web apps/web
RUN pnpm --filter @orderbol/web run build

FROM node:24.23.0-bookworm-slim AS runtime
ENV NODE_ENV=production     NEXT_TELEMETRY_DISABLED=1     PORT=3000     HOSTNAME=0.0.0.0
WORKDIR /app
COPY --from=build --chown=node:node /repo/apps/web/.next/standalone ./
COPY --from=build --chown=node:node /repo/apps/web/.next/static ./apps/web/.next/static
COPY --from=build --chown=node:node /repo/apps/web/public ./apps/web/public
USER node
EXPOSE 3000
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3   CMD ["node", "-e", "fetch('http://127.0.0.1:3000/healthz').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"]
CMD ["node", "apps/web/server.js"]

# syntax=docker/dockerfile:1
# OrderBol gateway. Build from the repo root:
#   docker build -f services/gateway/Dockerfile -t orderbol-gateway .

FROM node:24.23.0-bookworm-slim AS base
ENV PNPM_HOME=/pnpm     PATH=/pnpm:$PATH     COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable && corepack prepare pnpm@11.10.0 --activate
WORKDIR /repo
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY services/gateway/package.json services/gateway/package.json
COPY apps/web/package.json apps/web/package.json

FROM base AS build
RUN --mount=type=cache,id=pnpm,target=/pnpm/store     pnpm install --frozen-lockfile --filter @orderbol/gateway
COPY services/gateway services/gateway
RUN pnpm --filter @orderbol/gateway run build  && pnpm --filter @orderbol/gateway deploy --prod --legacy /out

FROM node:24.23.0-bookworm-slim AS runtime
ENV NODE_ENV=production
WORKDIR /app
COPY --from=build --chown=node:node /out/package.json ./package.json
COPY --from=build --chown=node:node /out/node_modules ./node_modules
COPY --from=build --chown=node:node /repo/services/gateway/dist ./dist
# The committed results that the owner's dashboard shows (EVALS_RESULTS_DIR)
COPY evals/results ./evals/results
USER node
EXPOSE 4000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3   CMD ["node", "-e", "fetch('http://127.0.0.1:4000/healthz').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"]
CMD ["node", "dist/server.js"]

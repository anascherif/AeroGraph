# AeroGraph companion dashboard (Next.js).
# Build from the repository root:  docker build -f docker/dashboard.Dockerfile .
FROM node:22-alpine AS build
WORKDIR /app
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
# Baked into the client bundle. The address can still be changed at runtime
# in the dashboard's Connection settings.
ARG NEXT_PUBLIC_AEROGRAPH_API=http://localhost:8000
ENV NEXT_PUBLIC_AEROGRAPH_API=$NEXT_PUBLIC_AEROGRAPH_API \
    NEXT_TELEMETRY_DISABLED=1
RUN pnpm build && pnpm prune --prod

FROM node:22-alpine
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1
COPY --from=build --chown=node:node /app/package.json ./
COPY --from=build --chown=node:node /app/node_modules ./node_modules
COPY --from=build --chown=node:node /app/.next ./.next
COPY --from=build --chown=node:node /app/public ./public
COPY --from=build --chown=node:node /app/next.config.mjs ./
USER node
EXPOSE 3000
CMD ["node_modules/.bin/next", "start", "-p", "3000"]

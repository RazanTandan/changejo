# syntax=docker/dockerfile:1
#
# ChangeJo frontend image (Next.js). Built and started by ../compose.yaml.
#
# Three stages: "deps" installs packages, "build" runs `next build` in
# standalone mode, "runtime" keeps only the minimal server Next.js produced
# (no source code, no dev tools, no full node_modules).

# Same version as the native setup; change it deliberately, not by accident.
ARG NODE_IMAGE=node:24.12.0-trixie-slim

# --- deps: install exactly what package-lock.json says --------------------------
FROM ${NODE_IMAGE} AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

# --- build ----------------------------------------------------------------------
FROM ${NODE_IMAGE} AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1 \
    CHANGEJO_STANDALONE=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

# --- runtime: what actually runs ------------------------------------------------
FROM ${NODE_IMAGE} AS runtime
WORKDIR /app
# HOSTNAME=0.0.0.0: listen on the container's network. compose.yaml publishes
# the port on 127.0.0.1 only, so it is reachable from this computer alone.
# BACKEND_INTERNAL_URL: the backend's name on the private Docker network.
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000 \
    BACKEND_INTERNAL_URL=http://backend:8000
# Files stay owned by root (read-only for the app); only the cache is writable.
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
COPY --from=build /app/public ./public
RUN mkdir -p .next/cache && chown node:node .next/cache
# "node" is the ordinary (non-root) user that comes with the Node image.
USER node
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:3000/').then(r => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]
CMD ["node", "server.js"]

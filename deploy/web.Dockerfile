FROM node:26-bookworm-slim@sha256:4a5807762790d6e489c993634938788d597859e636be4c5219f4f3690119ba2f AS build
ENV NEXT_TELEMETRY_DISABLED=1
# pnpm comes from corepack at the version and SHA-512 pinned in package.json's packageManager field.
RUN corepack enable
WORKDIR /repo/apps/web
COPY apps/web/package.json apps/web/pnpm-lock.yaml apps/web/.npmrc ./
RUN corepack install && pnpm install --frozen-lockfile
COPY apps/web ./
RUN pnpm build && pnpm prune --prod

FROM node:26-bookworm-slim@sha256:4a5807762790d6e489c993634938788d597859e636be4c5219f4f3690119ba2f
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1
WORKDIR /repo/apps/web
COPY --from=build /repo/apps/web ./
USER node
CMD ["node", "node_modules/next/dist/bin/next", "start", "--hostname", "0.0.0.0", "--port", "3000"]

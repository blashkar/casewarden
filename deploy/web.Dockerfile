FROM node:24-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS build
ENV NEXT_TELEMETRY_DISABLED=1
# pnpm comes from corepack at the version and SHA-512 pinned in package.json's packageManager field.
RUN corepack enable
WORKDIR /repo/apps/web
COPY apps/web/package.json apps/web/pnpm-lock.yaml apps/web/.npmrc ./
RUN corepack install && pnpm install --frozen-lockfile
COPY apps/web ./
RUN pnpm build && pnpm prune --prod

FROM node:24-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1
WORKDIR /repo/apps/web
COPY --from=build /repo/apps/web ./
USER node
CMD ["node", "node_modules/next/dist/bin/next", "start", "--hostname", "0.0.0.0", "--port", "3000"]

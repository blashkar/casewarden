FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS build
ENV NEXT_TELEMETRY_DISABLED=1
# pnpm comes from corepack at the version and SHA-512 pinned in package.json's packageManager field.
RUN corepack enable
WORKDIR /repo/apps/web
COPY apps/web/package.json apps/web/pnpm-lock.yaml apps/web/.npmrc ./
RUN corepack install && pnpm install --frozen-lockfile
COPY apps/web ./
RUN pnpm build && pnpm prune --prod

FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202
# Security fixes Debian has published since the base image was built, and no npm or corepack: the app runs with
# node alone, and a package manager (with what it bundles) is only something to patch. CI scans what is left.
RUN apt-get update && apt-get -y upgrade && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
              /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1
WORKDIR /repo/apps/web
COPY --from=build /repo/apps/web ./
USER node
CMD ["node", "node_modules/next/dist/bin/next", "start", "--hostname", "0.0.0.0", "--port", "3000"]

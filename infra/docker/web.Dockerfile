# syntax=docker/dockerfile:1.10
#
# web -- Next.js app and BFF. UI and server-side session only: no OCR, no RAG batch, no long
# generation, no queue credentials, no storage credentials.
#
#   build context : repo root
#   requires      : docagent/node-base:$GIT_SHA and docagent/node-base:toolchain-$GIT_SHA
#   scratch mounts: tmpfs /tmp, tmpfs /app/apps/web/.next/cache (Next.js runtime cache)
#   listens on    : 3000/tcp, internal network only -- never published (see infra/compose/)

ARG GIT_SHA
ARG BASE_DIGEST
# No default: CI passes the digest of the base it just built. An absent value must fail
# the build, not silently label the image with a placeholder.

# ------------------------------------------------------------------- deps ----
FROM docagent/node-base:toolchain-${GIT_SHA} AS deps

WORKDIR /src

# Workspace manifests only: the install layer is reused until a lockfile changes.
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml /src/
COPY apps/web/package.json /src/apps/web/
COPY packages/contracts/package.json /src/packages/contracts/
COPY packages/ui/package.json /src/packages/ui/

# --frozen-lockfile: a resolution that differs from the committed lockfile is a build failure,
# never an automatic update. Path filter avoids depending on a package name.
RUN pnpm install --frozen-lockfile --filter "./apps/web..."

# ------------------------------------------------------------------ build ----
FROM docagent/node-base:toolchain-${GIT_SHA} AS build

ARG GIT_SHA
ARG SOURCE_DATE_EPOCH

WORKDIR /src
COPY --from=deps /src /src
COPY tsconfig.json tsconfig.base.json /src/
COPY packages /src/packages
COPY apps/web /src/apps/web

# No build secret is passed: anything the browser bundle could capture must not exist at build
# time. Provider keys and session secrets are read by the server at run time only.
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1
RUN pnpm --filter "./apps/web" build

RUN : "${SOURCE_DATE_EPOCH:?SOURCE_DATE_EPOCH is required for a reproducible build}" \
 && find /src/apps/web/.next/standalone /src/apps/web/.next/static \
      -newermt "@${SOURCE_DATE_EPOCH}" -print0 \
    | xargs -0r touch --no-dereference --date="@${SOURCE_DATE_EPOCH}"

# ---------------------------------------------------------------- runtime ----
FROM docagent/node-base:${GIT_SHA} AS runtime

ARG GIT_SHA
ARG SOURCE_DATE_EPOCH
ARG BASE_DIGEST

LABEL org.opencontainers.image.title="docagent-web" \
      org.opencontainers.image.description="DocAgent Next.js surface and BFF" \
      org.opencontainers.image.source="https://github.com/RAGNAROK-ISITCOM2026/docAgent" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${SOURCE_DATE_EPOCH}" \
      org.opencontainers.image.licenses="LicenseRef-DocAgent-Proprietary" \
      org.opencontainers.image.base.name="docagent/node-base" \
      org.opencontainers.image.base.digest="${BASE_DIGEST}"

RUN groupadd --system --gid 10001 web \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
            --shell /usr/sbin/nologin web

WORKDIR /app

# Standalone output only: no node_modules tree, no source, no test files, no package manager.
# Owned by root so the running process cannot rewrite its own bundle.
COPY --from=build --chown=0:0 /src/apps/web/.next/standalone /app/
COPY --from=build --chown=0:0 /src/apps/web/.next/static /app/apps/web/.next/static
COPY --from=build --chown=0:0 /src/apps/web/public /app/apps/web/public

# Mountpoint for the tmpfs that holds the Next.js runtime cache; the rest of the rootfs is
# read-only, so this is the only writable path under /app.
RUN install -d -o 10001 -g 10001 -m 0700 /app/apps/web/.next/cache

# --max-old-space-size=512 keeps the heap inside the 768m budget in infra/README.md with room
# for the V8 overhead that is not heap.
ENV PORT=3000 \
    HOSTNAME=0.0.0.0 \
    NODE_ENV=production \
    NODE_OPTIONS=--max-old-space-size=512 \
    NEXT_TELEMETRY_DISABLED=1 \
    TMPDIR=/tmp

EXPOSE 3000

USER 10001:10001

# /healthz must be a static route handler: no API call, no session read, no personal data.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3000/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]

CMD ["node", "apps/web/server.js"]

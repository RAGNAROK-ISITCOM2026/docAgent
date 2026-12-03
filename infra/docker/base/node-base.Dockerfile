# syntax=docker/dockerfile:1.10
#
# Shared Node layer for `web`.
#
# Built once per commit, two targets:
#   --target toolchain -> docagent/node-base:toolchain-<git-sha>   pnpm + build tools, never shipped
#   --target runtime   -> docagent/node-base:<git-sha>             shipped base for web
#
# Both upstream images MUST be the same Node patch release: the Next.js standalone server is
# built against one ABI and executed on the other.
#
# Every `@sha256:` literal below is registered in ../pins.lock.

# pins.lock: node-toolchain -- TODO(pin)
FROM node:22.12.0-bookworm@sha256:0e910f435308c36ea60b4cfd7b80208044d77a074d16b768a81901ce938a62dc AS toolchain

# Corepack activates the pnpm version demanded by package.json#packageManager. Doing it in the
# base means the unit build never resolves a package manager version at build time.
ENV PNPM_HOME=/pnpm \
    PATH=/pnpm:$PATH \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0 \
    CI=1 \
    NEXT_TELEMETRY_DISABLED=1
RUN corepack enable pnpm

# pins.lock: node-runtime -- TODO(pin)
FROM node:22.12.0-bookworm-slim@sha256:35531c52ce27b6575d69755c73e65d4468dba93a25644eed56dc12879cae9213 AS runtime

ARG GIT_SHA
ARG SOURCE_DATE_EPOCH

LABEL org.opencontainers.image.title="docagent-node-base" \
      org.opencontainers.image.description="Shared non-root Node runtime layer for the DocAgent web unit" \
      org.opencontainers.image.source="https://github.com/RAGNAROK-ISITCOM2026/docAgent" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${SOURCE_DATE_EPOCH}" \
      org.opencontainers.image.licenses="LicenseRef-DocAgent-Proprietary" \
      org.opencontainers.image.base.name="node:22.12.0-bookworm-slim"

# No package manager in the runtime layer: the standalone bundle carries its own dependencies,
# so pnpm/npm would only be an attack surface. The upstream image ships npm; it is unusable
# under a read-only rootfs as a non-root user, and CI asserts no install happens at run time.
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    TMPDIR=/tmp \
    LANG=C.UTF-8

# UID/GID is fixed in the unit image (web 10001), not here: this layer is shared and must not
# own a runtime identity.

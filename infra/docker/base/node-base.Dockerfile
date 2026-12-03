# syntax=docker/dockerfile:1.10
#
# Shared Node layer for `web`.
#
# Built once per commit, two targets:
#   --target toolchain -> docagent/node-base:toolchain-<git-sha>   bun + Node, never shipped
#   --target runtime   -> docagent/node-base:<git-sha>             shipped base for web
#
# Both upstream images MUST be the same Node patch release: the Next.js standalone server is
# built against one ABI and executed on the other.
#
# The package manager is **bun**, not pnpm: the repo root declares
# `"packageManager": "bun@1.4.2"` with `"workspaces": ["apps/*","packages/*"]` and ships
# `bun.lock`. There is no `pnpm-lock.yaml` and no `pnpm-workspace.yaml` anywhere in the tree, so
# a corepack/pnpm toolchain could only ever resolve dependencies from scratch -- which is exactly
# the non-reproducible install `--frozen-lockfile` exists to forbid.
#
# Node still runs the build and the shipped server: Next.js emits a standalone server targeting
# the Node ABI, and the runtime stage below executes it with `node`. bun is the installer and
# script runner only.
#
# Every `@sha256:` literal below is registered in ../pins.lock.

# pins.lock: node-toolchain
FROM node:22.12.0-bookworm@sha256:0e910f435308c36ea60b4cfd7b80208044d77a074d16b768a81901ce938a62dc AS toolchain

# bun arrives as a pinned binary copied out of its official image rather than through an install
# script: `curl | bash` would resolve a version at build time and reach the network from a build
# layer. The debian variant is deliberate -- its binary is glibc-linked and this stage is
# bookworm, so the musl/alpine variant would not execute here.
# pins.lock: bun
COPY --from=oven/bun:1.4.2-debian@sha256:4f6e31d1a54d6a3dd312daef655fc998101b5043d52e12592ac293ef04b9bc73 /usr/local/bin/bun /usr/local/bin/bun

# BUN_INSTALL_CACHE_DIR points at /tmp: a package-manager cache baked into a layer is dead
# weight and defeats reproducibility. CI=1 keeps every tool non-interactive.
ENV BUN_INSTALL=/usr/local \
    BUN_INSTALL_CACHE_DIR=/tmp/.bun-cache \
    CI=1 \
    NEXT_TELEMETRY_DISABLED=1

# Fail now, not three stages later, if the binary did not come across executable.
RUN bun --version

# pins.lock: node-runtime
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
# so bun/npm would only be an attack surface. bun is deliberately NOT copied into this stage.
# The upstream image ships npm; it is unusable under a read-only rootfs as a non-root user, and
# CI asserts no install happens at run time.
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    TMPDIR=/tmp \
    LANG=C.UTF-8

# UID/GID is fixed in the unit image (web 10001), not here: this layer is shared and must not
# own a runtime identity.

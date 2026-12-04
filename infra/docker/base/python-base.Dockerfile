# syntax=docker/dockerfile:1.10
#
# Shared Python layer for `api`, `worker-ocr` and `worker-agent`.
#
# Built once per commit, two targets:
#   --target toolchain -> docagent/python-base:toolchain-<git-sha>   compiler + uv, never shipped
#   --target runtime   -> docagent/python-base:<git-sha>             shipped base for the units
#
# Both upstream images MUST be the same CPython patch release. A virtualenv produced in
# `toolchain` is copied verbatim into a unit runtime, so /usr/local/bin/python3.12 has to be
# byte-identical on both sides or the venv shebangs break.
#
# Every `@sha256:` literal below is registered in ../pins.lock. CI fails the build if a digest
# in this file is absent from pins.lock or is a floating tag.

# pins.lock: python-toolchain
FROM python:3.12.16-bookworm@sha256:5f0cc9bc924d72614831d2b1575de5d7c4114609a0d42ca60dfc2f0abca10dd6 AS toolchain

# uv is copied as a static binary instead of pip-installed: no index access, no resolver run.
# pins.lock: uv
COPY --from=ghcr.io/astral-sh/uv:0.5.14@sha256:f0786ad49e2e684c18d38697facb229f538a6f5e374c56f54125aabe7d14b3f7 /uv /usr/local/bin/uv

# UV_NO_CACHE: a cache directory in a layer is dead weight and defeats reproducibility.
# UV_PYTHON_DOWNLOADS=never: the interpreter must be the pinned one, never fetched at build.
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# A private index, if one is ever needed, is passed as a BuildKit secret and never as a build
# arg or ENV. Pattern for the unit Dockerfile that would need it:
#   RUN --mount=type=secret,id=uv_index_url,env=UV_INDEX_URL uv sync --frozen
# The secret is a mount, so it appears in no layer and in no image history.

# pins.lock: python-runtime
FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime

ARG GIT_SHA
ARG SOURCE_DATE_EPOCH

LABEL org.opencontainers.image.title="docagent-python-base" \
      org.opencontainers.image.description="Shared non-root Python runtime layer for DocAgent api and workers" \
      org.opencontainers.image.source="https://github.com/RAGNAROK-ISITCOM2026/docAgent" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${SOURCE_DATE_EPOCH}" \
      org.opencontainers.image.licenses="LicenseRef-DocAgent-Proprietary" \
      org.opencontainers.image.base.name="python:3.12.16-slim-bookworm"

# PYTHONDONTWRITEBYTECODE: the root filesystem is read-only at runtime, so a .pyc write would
# raise instead of being silently skipped. Bytecode is pre-compiled at build time by uv.
# TMPDIR: every unit gets a tmpfs at /tmp; nothing may be written to an image path.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    TMPDIR=/tmp \
    LANG=C.UTF-8

# No user is created here: the UID/GID is fixed per unit (api 10002, worker-ocr 10003,
# worker-agent 10004) so one compromised unit cannot impersonate another on a shared volume.

# Debian security updates on top of the pinned image. scan/policy.md §2 fails any HIGH with a fix
# available, and the official image lags Debian's security archive (2026-12-04: python:3.12.16-
# slim-bookworm still carried 6 fixable HIGH). This makes the layer non-reproducible - a trade the
# maintainer accepted on 2026-12-04: a shipped, fixable vulnerability outranks a bit-identical rebuild.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*

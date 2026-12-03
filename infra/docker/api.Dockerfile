# syntax=docker/dockerfile:1.10
#
# api -- FastAPI: public /api/v1, policy, documents, privacy, realtime, LLM gateway.
#
#   build context : repo root
#   build         : docker buildx build -f infra/docker/api.Dockerfile \
#                     --build-arg GIT_SHA --build-arg SOURCE_DATE_EPOCH --build-arg BASE_DIGEST \
#                     -t docagent/api:$GIT_SHA .
#   requires      : docagent/python-base:$GIT_SHA built first (base/python-base.Dockerfile)
#   scratch mounts: tmpfs /tmp
#   listens on    : 8000/tcp, internal network only -- never published (see infra/compose/)
#
# GIT_SHA resolves the shared base by an immutable per-commit tag; BASE_DIGEST records that
# base's digest in the image labels so provenance stays digest-exact without requiring the base
# to be pushed to a registry before the unit builds.

ARG GIT_SHA
ARG BASE_DIGEST
# No default: CI passes the digest of the base it just built. An absent value must fail
# the build, not silently label the image with a placeholder.

# ---------------------------------------------------------------- builder ----
# pins.lock: python-toolchain -- TODO(pin)
FROM python:3.12.8-bookworm@sha256:68ca65265c466f4b64f8ddab669e13bcba8d4ba77ec4c26658d36f2b9d1b1cad AS builder

# pins.lock: uv -- TODO(pin)
COPY --from=ghcr.io/astral-sh/uv:0.5.14@sha256:f0786ad49e2e684c18d38697facb229f538a6f5e374c56f54125aabe7d14b3f7 /uv /usr/local/bin/uv

ARG SOURCE_DATE_EPOCH

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /src/services/api

# Manifests before sources: the dependency layer survives an application-code change.
COPY services/api/pyproject.toml services/api/uv.lock /src/services/api/
COPY services/shared/pyproject.toml /src/services/shared/
RUN uv sync --frozen --no-dev --no-install-project

COPY services/shared /src/services/shared
COPY services/api /src/services/api
# --no-editable installs the package into the venv, so the runtime stage needs no source tree.
RUN uv sync --frozen --no-dev --no-editable

# Reproducibility: unset SOURCE_DATE_EPOCH must fail the build, not silently produce a
# timestamp-dependent image.
RUN : "${SOURCE_DATE_EPOCH:?SOURCE_DATE_EPOCH is required for a reproducible build}" \
 && find /opt/venv -newermt "@${SOURCE_DATE_EPOCH}" -print0 \
    | xargs -0r touch --no-dereference --date="@${SOURCE_DATE_EPOCH}"

# ---------------------------------------------------------------- runtime ----
FROM docagent/python-base:${GIT_SHA} AS runtime

ARG GIT_SHA
ARG SOURCE_DATE_EPOCH
ARG BASE_DIGEST

LABEL org.opencontainers.image.title="docagent-api" \
      org.opencontainers.image.description="DocAgent API plane: REST, policy, documents, privacy, realtime" \
      org.opencontainers.image.source="https://github.com/RAGNAROK-ISITCOM2026/docAgent" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${SOURCE_DATE_EPOCH}" \
      org.opencontainers.image.licenses="LicenseRef-DocAgent-Proprietary" \
      org.opencontainers.image.base.name="docagent/python-base" \
      org.opencontainers.image.base.digest="${BASE_DIGEST}"

RUN groupadd --system --gid 10002 api \
 && useradd --system --uid 10002 --gid 10002 --no-create-home --home-dir /nonexistent \
            --shell /usr/sbin/nologin api

# Owned by root, readable by all: the application must never be able to modify its own code.
COPY --from=builder --chown=0:0 /opt/venv /opt/venv

# WEB_CONCURRENCY=2 and the heap-free pool fit the 1280m / 1.5 CPU budget in infra/README.md.
# Compose may override `command:`; it may not raise the memory limit without re-benchmarking.
ENV API_HOST=0.0.0.0 \
    API_PORT=8000 \
    WEB_CONCURRENCY=2 \
    TMPDIR=/tmp

EXPOSE 8000

USER 10002:10002

# Loopback probe: needs no egress and no extra binary. /healthz is liveness only -- it must not
# touch PostgreSQL, Redis or RabbitMQ (that is /readyz, which compose uses for depends_on).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=3).status==200 else 1)"]

# --no-access-log: uvicorn's access line carries the raw path and query string, which can hold
# document identifiers and user input. Request logging is the app middleware's job, with the
# allowlisted fields only (route template, status, latency, correlation_id).
# --proxy-headers is deliberately NOT set: forwarded identity is trusted by the app only when
# the peer is inside API_TRUSTED_PROXY_CIDRS, never by the ASGI server unconditionally.
CMD ["python", "-m", "uvicorn", "app.main:app", \
     "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "2", "--no-access-log", "--no-server-header", \
     "--timeout-keep-alive", "15"]

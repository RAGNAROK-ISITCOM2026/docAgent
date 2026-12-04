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
# pins.lock: python-toolchain
FROM python:3.12.16-bookworm@sha256:5f0cc9bc924d72614831d2b1575de5d7c4114609a0d42ca60dfc2f0abca10dd6 AS builder

# pins.lock: uv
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
# docagent-contracts is a [tool.uv.sources] path dependency too (services/api/pyproject.toml:52).
# Without its manifest here the manifest layer cannot resolve the lock at all and the build dies
# with `Distribution not found at: file:///src/packages/contracts`.
COPY packages/contracts/pyproject.toml /src/packages/contracts/

# --extra http      the transport: fastapi, uvicorn[standard], python-multipart. The CMD at the
#                   bottom of this file runs `python -m uvicorn`, so without this extra the image
#                   builds green and then dies at start with "No module named uvicorn".
# --extra adapters  the composition root's I/O clients: asyncpg, aio-pika, redis. Both extras are
#                   optional in pyproject.toml on purpose, so the rules this unit owns (policy,
#                   caps, SSRF, the log allowlist) stay testable with pydantic alone, and `wire()`
#                   fails closed with `missing_driver` when a driver is absent. A deployed API
#                   plane needs every one of them: an image that fails closed on every request is
#                   not a shipped API.
# --no-dev stays: no pytest in a runtime image.
#
# --no-install-package docagent-shared is required, not an optimisation. `--no-install-project`
# skips the ROOT project only; `docagent-shared` is a [tool.uv.sources] path dependency, so uv
# still tries to build its wheel here -- and its pyproject declares
# `[tool.setuptools] packages = ["docagent_shared"]`, a directory this layer has deliberately not
# copied yet. Without this flag the build dies with
#   error: package directory 'docagent_shared' does not exist
# Excluding it keeps this layer to third-party wheels, which is what makes it survive an
# application-code change; the sync below installs shared and api once the sources are present.
RUN uv sync --frozen --no-dev --no-install-project --no-install-package docagent-shared \
      --no-install-package docagent-contracts \
      --extra http --extra adapters --extra migrations

COPY services/shared /src/services/shared
COPY services/api /src/services/api
# generated/python/ is the package body (package-dir in packages/contracts/pyproject.toml:33),
# and the schemas ship as package data so a service validates a payload against the same file
# its models were generated from.
COPY packages/contracts /src/packages/contracts
# --no-editable installs the package into the venv, so the runtime stage needs no source tree.
# --extra migrations brings alembic in for the one-shot `migrations` unit
# (infra/compose/compose.yaml:236), which runs THIS image as `alembic upgrade head`. Without it
# that container cannot start and the schema can only ever be applied by hand from a checkout.
RUN uv sync --frozen --no-dev --no-editable --extra http --extra adapters --extra migrations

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


# The guard the ARG comment above promises. Without it an absent BASE_DIGEST does not fail: the
# LABEL below simply renders org.opencontainers.image.base.digest="" and the image ships claiming
# to be built on nothing, which is exactly the silent placeholder the comment forbids.
RUN : "${BASE_DIGEST:?BASE_DIGEST is required so the image records the base it was built on}"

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

# The migration chain, for the one-shot `migrations` unit (infra/compose/compose.yaml:236).
# Root-owned and read-only to uid 10002 for the same reason the venv is: a migration IS code,
# and the process applying it must not be able to rewrite it.
# The path stays repo-relative because packages/db/migrations/alembic.ini declares
# `script_location = packages/db/migrations` and `prepend_sys_path = packages/db/migrations`, both resolved
# against the working directory -- so the unit runs from /srv with
# `-c packages/db/migrations/alembic.ini`, the identical invocation scripts/migrate.sh uses. A second
# layout that existed only inside the image would be a third thing to keep in step.
# Only packages/db/migrations reaches the build context; .dockerignore keeps packages/db/fixtures (synthetic
# document bytes), packages/db/queries and packages/db/schema out.
COPY --chown=0:0 packages/db/migrations /srv/packages/db/migrations
WORKDIR /srv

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

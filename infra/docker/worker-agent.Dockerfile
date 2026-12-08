# syntax=docker/dockerfile:1.10
#
# worker-agent -- LangGraph orchestrator, agents, retrieval, export rendering.
#
#   build context : repo root
#   requires      : docagent/python-base:$GIT_SHA (the same shared layer as api and worker-ocr)
#   scratch mounts: tmpfs /tmp, tmpfs /scratch (export rendering, checkpoint staging)
#   listens on    : nothing. No HTTP port, no inbound socket.
#   egress        : data unit, Qdrant (internal), OTLP collector, tenant-activated provider
#                   endpoint only -- see egress-allowlist.md. No generative weights in this image;
#                   one CPU embedding model (multilingual-e5-small, ONNX) is baked at build time.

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

WORKDIR /src/services/worker-agent

COPY services/worker-agent/pyproject.toml services/worker-agent/uv.lock /src/services/worker-agent/
COPY services/shared/pyproject.toml /src/services/shared/
# --no-install-package docagent-shared is required, not an optimisation. `--no-install-project`
# skips the ROOT project only; `docagent-shared` is a [tool.uv.sources] path dependency, so uv
# still tries to build its wheel here -- and its pyproject declares
# `[tool.setuptools] packages = ["docagent_shared"]`, a directory this layer has deliberately
# not copied yet, so the build dies with
#   error: package directory 'docagent_shared' does not exist
# Excluding it keeps this layer to third-party wheels, which is what makes it survive an
# application-code change; the sync below installs shared and the unit once sources are present.
# --extra runtime installs aio-pika and httpx. services/worker-agent/pyproject.toml line 25
# states the requirement outright - "the runtime image must install this extra" - and this
# Dockerfile did not, so every container built from it logged
#   worker.startup_refused error_code=runtime_extra_not_installed invalid_fields=[aio_pika, httpx]
# and restart-looped on exit 78. The guard is correct; the image was wrong. It must be on BOTH
# sync lines: the first is the layer that actually resolves third-party wheels.
# --extra qdrant (qdrant-client) and --extra embeddings (fastembed + onnxruntime) follow the same
# rule: on both lines, or the second sync installs what the first did not cache.
# --extra pdf (weasyprint + pypdf, ADR 0022) is the export worker's: without it every PDF export
# refuses `export_renderer_unavailable`. Same rule, both lines.
RUN uv sync --frozen --no-dev --extra runtime --extra qdrant --extra embeddings --extra pdf \
      --no-install-project --no-install-package docagent-shared

COPY services/shared /src/services/shared
COPY services/worker-agent /src/services/worker-agent
RUN uv sync --frozen --no-dev --extra runtime --extra qdrant --extra embeddings --extra pdf \
      --no-editable

# Embedding model, downloaded HERE because the runtime has no egress to Hugging Face and runs with
# HF_HUB_OFFLINE=1. This grows the image by about 0.5 GB (onnx/model.onnx alone is 470 MB fp32).
# fastembed fetches the repository's `main` branch, so the two files that decide the vectors are
# checked against the digests Hugging Face published on 2026-12-08 (repo revision
# 614241f622f53c4eeff9890bdc4f31cfecc418b3): an upstream change fails the build instead of
# silently producing vectors that no longer match the stored collection.
ENV FASTEMBED_CACHE_PATH=/opt/models/fastembed \
    HF_HUB_DISABLE_TELEMETRY=1
RUN /opt/venv/bin/python -m orchestrator.adapters.embedder \
 && onnx="$(find /opt/models/fastembed -path '*/onnx/model.onnx' -print -quit)" \
 && test -n "$onnx" \
 && echo "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665  ${onnx}" \
    | sha256sum --check --strict - \
 && tokenizer="$(find /opt/models/fastembed -name tokenizer.json -print -quit)" \
 && test -n "$tokenizer" \
 && echo "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39  ${tokenizer}" \
    | sha256sum --check --strict -

RUN : "${SOURCE_DATE_EPOCH:?SOURCE_DATE_EPOCH is required for a reproducible build}" \
 && find /opt/venv /opt/models -newermt "@${SOURCE_DATE_EPOCH}" -print0 \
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

LABEL org.opencontainers.image.title="docagent-worker-agent" \
      org.opencontainers.image.description="DocAgent agent worker: LangGraph runs, tool broker, retrieval, export" \
      org.opencontainers.image.source="https://github.com/RAGNAROK-ISITCOM2026/docAgent" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${SOURCE_DATE_EPOCH}" \
      org.opencontainers.image.licenses="LicenseRef-DocAgent-Proprietary" \
      org.opencontainers.image.base.name="docagent/python-base" \
      org.opencontainers.image.base.digest="${BASE_DIGEST}"

RUN groupadd --system --gid 10004 worker-agent \
 && useradd --system --uid 10004 --gid 10004 --no-create-home --home-dir /nonexistent \
            --shell /usr/sbin/nologin worker-agent \
 && install -d -o 10004 -g 10004 -m 0770 /scratch

# Native libraries and fonts for the designed PDF exports (ADR 0022). WeasyPrint dlopens Pango at
# import, so without these the export worker refuses every PDF (`engine_unavailable`); it never
# falls back. Debian bookworm package names (python-base is python:3.12.16-slim-bookworm):
# - libpango-1.0-0, libpangoft2-1.0-0: layout; pulls libharfbuzz0b (shaping, bidi) and fontconfig
# - libharfbuzz-subset0: font subsetting, so only the glyphs used are embedded
# - fonts-dejavu-core: DejaVu Sans/Serif/Mono, Latin and Arabic coverage
# - fonts-noto-core: Noto Serif/Sans and Noto Naskh/Sans Arabic, the Arabic faces the CSS names
# fc-cache runs here, as root, so the read-only root filesystem never needs a font cache write.
# No font is fetched at render time: the CSS names families, fontconfig resolves them locally.
RUN apt-get update \
 && apt-get install --yes --no-install-recommends \
      libpango-1.0-0 \
      libpangoft2-1.0-0 \
      libharfbuzz-subset0 \
      fontconfig \
      fonts-dejavu-core \
      fonts-noto-core \
 && apt-get clean \
 && find /var/lib/apt/lists -mindepth 1 -delete \
 && fc-cache --force --system-only \
 && fc-list :lang=ar family | grep -q .

COPY --from=builder --chown=0:0 /opt/venv /opt/venv
# Fail the build, not the first export, if the engine cannot load its native libraries here.
RUN python -c "import weasyprint, pypdf"
# Root-owned and world-readable (0644/0755 from the build umask): uid 10004 can load the model
# but never rewrite it, and the read-only root filesystem enforces the same at run time.
COPY --from=builder --chown=0:0 /opt/models/fastembed /opt/models/fastembed

# No generative weights and no local generation: LLM calls go to the tenant-activated endpoint
# over HTTPS, with no offline fallback and no silent switch to another provider. The only local
# inference is the e5-small embedder above, which keeps document text inside this worker.
# HF_HUB_OFFLINE=1 turns a missing model into a startup refusal, never a download attempt.
ENV FASTEMBED_CACHE_PATH=/opt/models/fastembed \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1

ENV TMPDIR=/tmp \
    XDG_CACHE_HOME=/scratch \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1

# Same portless liveness contract as worker-ocr; the runner touches the file between graph nodes.
ENV WORKER_HEARTBEAT_PATH=/scratch/healthz \
    WORKER_HEARTBEAT_MAX_AGE_SECONDS=120

USER 10004:10004

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,sys,time;p=os.environ['WORKER_HEARTBEAT_PATH'];m=float(os.environ['WORKER_HEARTBEAT_MAX_AGE_SECONDS']);sys.exit(0 if os.path.exists(p) and (time.time()-os.path.getmtime(p))<m else 1)"]

CMD ["docagent-worker-agent"]

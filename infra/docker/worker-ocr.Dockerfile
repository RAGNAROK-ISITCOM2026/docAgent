# syntax=docker/dockerfile:1.10
#
# worker-ocr -- LiteParse + OCRia-nano-1. The only unit that touches raw uploaded bytes.
#
#   build context : repo root
#   requires      : docagent/python-base:$GIT_SHA, plus the model artefact staged at
#                   vendor/models/ocria-nano-1/ in the build context (see `weights` stage)
#   scratch mounts: tmpfs /tmp (small), tmpfs /scratch (page renders, OCR intermediates)
#   listens on    : nothing. No HTTP port, no inbound socket.
#   egress        : NONE at run time. Weights are baked; see egress-allowlist.md.

ARG GIT_SHA
ARG BASE_DIGEST
# No default: CI passes the digest of the base it just built. An absent value must fail
# the build, not silently label the image with a placeholder.

# ---------------------------------------------------------------- weights ----
# Model weights are baked so the running container needs no network at all. The artefact is
# staged into the build context by the operator and verified here against a digest that is
# reviewed in git -- a build-time download would make the image non-reproducible and would put
# an uncontrolled third party in the supply chain of the only unit that reads raw documents.
# pins.lock: python-toolchain
FROM python:3.12.16-bookworm@sha256:5f0cc9bc924d72614831d2b1575de5d7c4114609a0d42ca60dfc2f0abca10dd6 AS weights

ARG SOURCE_DATE_EPOCH
WORKDIR /opt/models

COPY vendor/models/ocria-nano-1/ ./ocria-nano-1/
COPY infra/docker/models/ocria-nano-1.sha256 ./ocria-nano-1.sha256

# Fail closed: a mismatched or unrecorded digest fails the build. Until the real digests are
# recorded, this stage cannot succeed -- that is intended, not a defect.
RUN sha256sum --check --strict ocria-nano-1.sha256 \
 && rm -f ocria-nano-1.sha256 \
 && : "${SOURCE_DATE_EPOCH:?SOURCE_DATE_EPOCH is required for a reproducible build}" \
 && find /opt/models -newermt "@${SOURCE_DATE_EPOCH}" -print0 \
    | xargs -0r touch --no-dereference --date="@${SOURCE_DATE_EPOCH}"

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

WORKDIR /src/services/worker-ocr

COPY services/worker-ocr/pyproject.toml services/worker-ocr/uv.lock /src/services/worker-ocr/
COPY services/shared/pyproject.toml /src/services/shared/
# --no-install-package docagent-shared is required, not an optimisation. `--no-install-project`
# skips the ROOT project only; `docagent-shared` is a [tool.uv.sources] path dependency, so uv
# still tries to build its wheel here -- and its pyproject declares
# `[tool.setuptools] packages = ["docagent_shared"]`, a directory this layer has deliberately
# not copied yet, so the build dies with
#   error: package directory 'docagent_shared' does not exist
# Excluding it keeps this layer to third-party wheels, which is what makes it survive an
# application-code change; the sync below installs shared and the unit once sources are present.
RUN uv sync --frozen --no-dev --no-install-project --no-install-package docagent-shared

COPY services/shared /src/services/shared
COPY services/worker-ocr /src/services/worker-ocr
RUN uv sync --frozen --no-dev --no-editable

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

LABEL org.opencontainers.image.title="docagent-worker-ocr" \
      org.opencontainers.image.description="DocAgent OCR worker: validation, antivirus gate, text extraction, Document IR" \
      org.opencontainers.image.source="https://github.com/RAGNAROK-ISITCOM2026/docAgent" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${SOURCE_DATE_EPOCH}" \
      org.opencontainers.image.licenses="LicenseRef-DocAgent-Proprietary" \
      org.opencontainers.image.base.name="docagent/python-base" \
      org.opencontainers.image.base.digest="${BASE_DIGEST}"

RUN groupadd --system --gid 10003 worker-ocr \
 && useradd --system --uid 10003 --gid 10003 --no-create-home --home-dir /nonexistent \
            --shell /usr/sbin/nologin worker-ocr \
 && install -d -o 10003 -g 10003 -m 0770 /scratch

COPY --from=builder --chown=0:0 /opt/venv /opt/venv
COPY --from=weights --chown=0:0 /opt/models /opt/models

# Offline switches are set in the image, not in compose: a missing env var must not be able to
# turn this unit into a network client. Egress is additionally denied at the network layer.
ENV OCR_MODEL_DIR=/opt/models/ocria-nano-1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HOME=/scratch \
    XDG_CACHE_HOME=/scratch \
    TMPDIR=/tmp

# One inference slot and single-threaded BLAS: the 1536m / 1.0 CPU budget in infra/README.md
# is per container, and an unbounded thread pool is the fastest way to breach it.
ENV OCR_CONCURRENCY=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_MAX_THREADS=1 \
    TOKENIZERS_PARALLELISM=false

# Liveness without a port and without egress: the consumer touches this file at least every
# 30s, including mid-page, so a wedged OCR run is detected rather than counted as healthy.
ENV WORKER_HEARTBEAT_PATH=/scratch/healthz \
    WORKER_HEARTBEAT_MAX_AGE_SECONDS=120

USER 10003:10003

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import os,sys,time;p=os.environ['WORKER_HEARTBEAT_PATH'];m=float(os.environ['WORKER_HEARTBEAT_MAX_AGE_SECONDS']);sys.exit(0 if os.path.exists(p) and (time.time()-os.path.getmtime(p))<m else 1)"]

CMD ["docagent-worker-ocr"]

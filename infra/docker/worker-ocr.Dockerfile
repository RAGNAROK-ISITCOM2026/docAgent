# syntax=docker/dockerfile:1.10
#
# worker-ocr -- OCRia-nano-1 / LiteParse on CPU. The only unit that touches raw uploaded bytes.
#
# ADR 0003 reinstated (ADR 0021 reverted): OCRia-nano-1 + LiteParse is the primary engine.
# The `weights` stage copies vendor/models/ocria-nano-1/ from the operator-staged artefact.
# This image is unbuildable without the verified artefact — that is the fail-closed state.
#
#   build context : repo root
#   requires      : docagent/python-base:$GIT_SHA + vendor/models/ocria-nano-1/ (operator-staged)
#   scratch mounts: tmpfs /tmp (small), tmpfs /scratch (page renders, OCR intermediates)
#   listens on    : nothing. No HTTP port, no inbound socket.
#   egress        : NONE at run time. Model weights baked at build time; see egress-allowlist.md.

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

# ---------------------------------------------------------------- weights ----
# This stage exists ONLY to verify the operator-staged OCRia-nano-1 artefact.
# The artefact is staged by the CI build job (runbook 15, step 2a) into vendor/models/ocria-nano-1/
# and verified against infra/docker/models/ocria-nano-1.sha256.
# If the artefact is absent or fails verification, the build fails here — fail closed.
# This stage MUST NOT be FROM scratch: the digest check needs /bin/sh and sha256sum, neither of
# which exists in an empty image. The pinned slim runtime supplies both without adding anything
# to the final worker image beyond the already verified /weights/ocria-nano-1/ copy.
# pins.lock: python-runtime
FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS weights
COPY vendor/models/ocria-nano-1/ /weights/ocria-nano-1/
COPY infra/docker/models/ocria-nano-1.sha256 /weights/ocria-nano-1.sha256
# Verify every file against the digest register. The register uses paths relative to /weights/ocria-nano-1/.
RUN cd /weights && sha256sum --check --strict ocria-nano-1.sha256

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

# System dependencies for OCRia-nano-1 / LiteParse:
# - poppler-utils for pdftoppm (page rendering)
# - libgomp1 for ONNX Runtime OpenMP
# - No tesseract: OCRia-nano-1 uses ONNX models only
RUN apt-get update \
 && apt-get install --yes --no-install-recommends \
      poppler-utils \
      libgomp1 \
 && apt-get clean \
 && find /var/lib/apt/lists -mindepth 1 -delete \
 && pdftoppm -v

# Copy verified OCRia-nano-1 artefact from weights stage
COPY --from=weights --chown=0:0 /weights/ocria-nano-1/ /opt/models/ocria-nano-1/

# Verify the artefact is present and readable (defense in depth: weights stage already verified)
RUN test -f /opt/models/ocria-nano-1/det.onnx \
     && test -f /opt/models/ocria-nano-1/rec_latin.onnx \
     && test -f /opt/models/ocria-nano-1/rec_world.onnx \
     && test -f /opt/models/ocria-nano-1/config.json

COPY --from=builder --chown=0:0 /opt/venv /opt/venv

# Offline switches: a missing env var must not turn this unit into a network client.
# Egress is additionally denied at the network layer.
ENV OCR_ENGINE_KIND=ocria-nano-1 \
    OCR_MODEL_DIR=/opt/models/ocria-nano-1 \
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
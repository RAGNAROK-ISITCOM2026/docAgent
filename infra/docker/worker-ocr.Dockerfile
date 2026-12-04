# syntax=docker/dockerfile:1.10
#
# worker-ocr -- Tesseract + pdftoppm. The only unit that touches raw uploaded bytes.
#
# ADR 0021 supersedes ADR 0003: the recogniser is a Debian package, not an operator-staged model.
# The `weights` stage that copied vendor/models/ocria-nano-1/ is gone, because that path has never
# existed and the stage therefore made this image unbuildable rather than merely unconfigured.
#
#   build context : repo root
#   requires      : docagent/python-base:$GIT_SHA. No staged artefact.
#   scratch mounts: tmpfs /tmp (small), tmpfs /scratch (page renders, OCR intermediates)
#   listens on    : nothing. No HTTP port, no inbound socket.
#   egress        : NONE at run time. Language data is installed at build time; see
#                   egress-allowlist.md.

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

# The two binaries `worker_ocr/engine.py` drives, and the language data they read. Installed
# here rather than staged: `DEFAULT_OCR_BINARY = "tesseract"` and `DEFAULT_RENDER_BINARY =
# "pdftoppm"` have been the implemented defaults all along, and `detect()` returns None when they
# are absent - which is why this image could never attach an OCR path.
#
# fra/ara/eng match engine.py's `DEFAULT_LANGUAGES = ("fr", "ar")` plus English. Arabic is here
# because the corpus is bilingual by specification; ADR 0021 records that its accuracy on this
# corpus is unmeasured.
#
# --no-install-recommends keeps the graphical and scanner dependencies tesseract otherwise pulls
# out of an image whose entire job is to read bytes off a tmpfs. The apt lists are dropped in the
# same layer so they never reach a published layer.
#
# The two --version calls are the build-time assertion that both binaries resolve: a package set
# that installed but left `tesseract` unreachable would otherwise only surface at run time, as a
# worker that starts and attaches no OCR path.
RUN apt-get update \
 && apt-get install --yes --no-install-recommends \
      tesseract-ocr \
      tesseract-ocr-fra \
      tesseract-ocr-ara \
      tesseract-ocr-eng \
      poppler-utils \
 && apt-get clean \
 && find /var/lib/apt/lists -mindepth 1 -delete \
 && tesseract --version \
 && pdftoppm -v

COPY --from=builder --chown=0:0 /opt/venv /opt/venv

# Offline switches are set in the image, not in compose: a missing env var must not be able to
# turn this unit into a network client. Egress is additionally denied at the network layer.
# OCR_MODEL_DIR is gone with the weights stage (ADR 0021). The HF_* switches stay: they cost
# nothing and keep the guarantee if a transitive dependency ever reaches for a hub.
# The recogniser this image actually contains (ADR 0021). Declared here for the same reason the
# offline switches are: a missing env var must not be able to change what this unit does. The
# code default is `tesseract` too, so the two cannot disagree - but an image that ships tesseract
# and says nothing about it would leave the choice to whoever wrote the compose file.
ENV OCR_ENGINE_KIND=tesseract \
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

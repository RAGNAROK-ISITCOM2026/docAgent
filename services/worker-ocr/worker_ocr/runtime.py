"""The composition root: environment -> real adapters -> a worker that actually consumes.

Until this module existed, `main()` logged `ocr.adapters_unavailable` and returned 78 on every
path. The refusal was right; the unconditional part was not. So the rule here is the narrow one:

    **every required adapter is present, or the process exits 78 with a stable code.**

Required means required. A worker with no scanner could process a document with no scanner at
all. A worker with no storage, no broker or no callback would consume nothing or report nothing.
A worker with no recogniser would turn every scanned page into `needs_review`, making a missing
binary look like a quality problem. None of those is a degraded mode worth having, so each is a
startup refusal naming the absent environment **variable** — never its value.

`OCR_ENGINE_KIND` is explicit on purpose. ADR 0003 decides OCRia-nano-1 driven by LiteParse, and
this module does not quietly substitute another recogniser for it: the OCRia path is the
default and needs its baked artefact, any substitute must be named by the operator, and
switching OCR off entirely must also be said out loud. Whichever is attached, the Document IR
records the engine per page, so a benchmark can always say what it measured.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from docagent_shared.ports import LoggerPort

from .amqp import URL_ENV as BROKER_URL_ENV
from .amqp import AmqpConfig, AmqpConsumer
from .antivirus import ENDPOINT_ENV as ANTIVIRUS_ENDPOINT_ENV
from .antivirus import ClamdAntivirus
from .callback import BASE_URL_ENV as CALLBACK_BASE_URL_ENV
from .callback import CallbackConfig, HttpOcrCallback
from .engine import (
    DEFAULT_LANGUAGES,
    LANGUAGES_ENV,
    OCR_BINARY_ENV,
    RENDER_BINARY_ENV,
    TesseractRunner,
    detect_onnx_ocr_runner,
    detect_render_binary,
    page_timeout,
    render_dpi,
    renderer_factory,
)
from .errors import WorkerConfigError
from .logs import NullLogger
from .objectstore import S3Config, S3ObjectStore, missing_storage_env
from .ocr import MODEL_DIR_ENV, LiteParseOcriaEngine, OcrEngineDescriptor
from .pdftext import native_source_factory
from .pipeline import PipelineDeps, SystemClock
from .validation import ValidationLimits

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .worker import WorkerConfig

ENGINE_KIND_ENV = "OCR_ENGINE_KIND"


class EngineKind(StrEnum):
    """Which recogniser the operator declares. None of these is a silent default."""

    OCRIA_NANO_1 = "ocria-nano-1"
    TESSERACT = "tesseract"
    NONE = "none"


class AdaptersUnavailableError(WorkerConfigError):
    # The stable code `main()` reports and `tests/test_worker.py` asserts on. It means "this
    # image is not configured to do the job", as distinct from `worker_config_invalid`, which
    # means "the configuration it was given is wrong".
    code = "runtime_adapters_unavailable"


class ResolvedEngine(NamedTuple):
    engine: LiteParseOcriaEngine | None
    kind: EngineKind
    languages: tuple[str, ...]


@dataclass(slots=True)
class Runtime:
    """Everything `main()` needs, plus the single teardown that releases all of it."""

    consumer: AmqpConsumer
    deps: PipelineDeps
    callback: HttpOcrCallback
    engine_kind: EngineKind
    closers: list[Any] = field(default_factory=list)

    def close(self) -> None:
        """Release every adapter. Each failure is suppressed: shutdown must always finish.

        A failing close must not mask the exit code the run already decided, and it must not
        stop the *other* adapters from being released.
        """
        for item in (self.consumer, self.callback, *self.closers):
            close = getattr(item, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()

    def log_fields(self) -> dict[str, object]:
        return {"engine_id": self.engine_kind.value}


def _engine_kind(environ: Mapping[str, str]) -> EngineKind:
    # ADR 0003 reinstated: OCRia-nano-1 is the engine this repository ships, so it is the
    # default an unset variable resolves to.
    raw = environ.get(ENGINE_KIND_ENV, "").strip().lower() or EngineKind.OCRIA_NANO_1.value
    try:
        return EngineKind(raw)
    except ValueError:
        raise AdaptersUnavailableError(
            "OCR engine kind is not one this worker implements", env_var=ENGINE_KIND_ENV
        ) from None


def build_ocr_engine(
    environ: Mapping[str, str], *, logger: LoggerPort | None = None
) -> ResolvedEngine:
    """Resolve the recogniser the operator declared, or refuse to start.

    The engine is `None` only for the explicitly declared off switch. Every other absence
    raises: a recogniser missing because the image lacks its binary must not look like a
    recogniser that is simply finding the pages hard.
    """
    log = logger or NullLogger()
    kind = _engine_kind(environ)
    if kind is EngineKind.NONE:
        # Declared, logged, and visible in every page's `error_code`. Pages routed to OCR fail
        # and reach `needs_review`; nothing is ever reported as extracted.
        log.warn("ocr.engine_disabled", env_var=ENGINE_KIND_ENV, engine_id=kind.value)
        return ResolvedEngine(None, kind, tuple(DEFAULT_LANGUAGES))

    if kind is EngineKind.OCRIA_NANO_1:
        # ADR 0003's engine (reinstated after ADR 0021 revert).
        # `detect_onnx_ocr_runner` refuses a non-local, non-absolute or absent model directory,
        # so a missing artefact is a startup refusal, never a runtime fetch.
        if not environ.get(MODEL_DIR_ENV, "").strip():
            raise AdaptersUnavailableError(
                "the OCRia-nano-1 artefact is not configured",
                env_var=[MODEL_DIR_ENV, ENGINE_KIND_ENV],
                engine_id=kind.value,
            )
        runner = detect_onnx_ocr_runner(environ)
        if runner is None:
            raise AdaptersUnavailableError(
                "ONNX Runtime or OCRia-nano-1 models not available in this image",
                env_var=[MODEL_DIR_ENV, ENGINE_KIND_ENV],
                engine_id=kind.value,
            )
        declared = LiteParseOcriaEngine.from_environment(environ)
        return ResolvedEngine(
            LiteParseOcriaEngine(descriptor=declared.describe(), runner=runner),
            kind,
            runner.languages,
        )

    # Tesseract fallback (operator-declared substitute)
    tesseract_runner: TesseractRunner | None = TesseractRunner.detect(environ)
    if tesseract_runner is None:
        raise AdaptersUnavailableError(
            "no OCR recogniser binary in this image",
            env_var=[OCR_BINARY_ENV, LANGUAGES_ENV],
            engine_id=kind.value,
        )

    # The descriptor names what is really attached, because the IR records the engine per page
    # and an IR that misreports its engine is worse than one reporting an unexpected name.
    return ResolvedEngine(
        LiteParseOcriaEngine(
            descriptor=OcrEngineDescriptor(
                engine_id=tesseract_runner.runner_id,
                model_id=tesseract_runner.runner_id,
                model_revision="+".join(tesseract_runner.languages),
                parser_id="none",
                baked_at_build=True,
                local_path=tesseract_runner.binary,
            ),
            runner=tesseract_runner,
        ),
        kind,
        tesseract_runner.languages,
    )


def build_pipeline_deps(
    *,
    storage: Any,
    antivirus: Any,
    engine: LiteParseOcriaEngine | None,
    scratch_dir: Path,
    render_binary: str | None,
    languages: Sequence[str],
    environ: Mapping[str, str],
    logger: LoggerPort,
    limits: ValidationLimits | None = None,
) -> PipelineDeps:
    """Assemble `PipelineDeps` from already-built adapters.

    Separate from `build_runtime` so the benchmark runner can drive the real extraction stack
    without a broker, a scanner endpoint or an API to call back to.
    """
    return PipelineDeps(
        storage=storage,
        antivirus=antivirus,
        native_source=native_source_factory(
            languages=languages, scratch_dir=scratch_dir, limits=limits, logger=logger
        ),
        renderer=renderer_factory(
            scratch_dir=scratch_dir,
            binary=render_binary,
            dpi=render_dpi(environ),
            timeout_seconds=page_timeout(environ),
        ),
        ocr_engine=engine,
        clock=SystemClock(),
        logger=logger,
    )


def build_runtime(
    config: WorkerConfig,
    *,
    env: Mapping[str, str] | None = None,
    logger: LoggerPort | None = None,
) -> Runtime:
    """Bind every port to its adapter. Raises `AdaptersUnavailableError` on any absence."""
    environ = os.environ if env is None else env
    log = logger or NullLogger()
    missing: list[str] = list(missing_storage_env(environ))

    storage_config = S3Config.from_env(environ)
    broker_config = AmqpConfig.from_env(environ)
    callback_config = CallbackConfig.from_env(environ)
    antivirus = ClamdAntivirus.from_env(environ)

    if broker_config is None:
        missing.append(BROKER_URL_ENV)
    if callback_config is None:
        missing.append(CALLBACK_BASE_URL_ENV)
    if antivirus is None:
        # Fail closed, and fail at startup: the alternative is a worker that reaches the
        # antivirus gate with nothing behind it.
        missing.append(ANTIVIRUS_ENDPOINT_ENV)
    if (
        missing
        or storage_config is None
        or broker_config is None
        or callback_config is None
        or antivirus is None
    ):
        # One refusal naming every absent variable, rather than four runs to discover four of
        # them. Listing `is None` for each adapter here is also what narrows them below.
        raise AdaptersUnavailableError(
            "a required runtime adapter is not configured", env_var=sorted(set(missing))
        )

    resolved = build_ocr_engine(environ, logger=log)
    render_binary = detect_render_binary(environ)
    if resolved.engine is not None and render_binary is None:
        # A recogniser with no way to turn page N into an image is not a recogniser. Refusing
        # here keeps the failure in the startup log instead of in every scanned document.
        raise AdaptersUnavailableError(
            "no page renderer binary in this image", env_var=RENDER_BINARY_ENV
        )
    if not antivirus.ping():
        raise AdaptersUnavailableError(
            "the antivirus scanner did not answer", env_var=ANTIVIRUS_ENDPOINT_ENV
        )

    storage = S3ObjectStore(storage_config)
    consumer = AmqpConsumer(broker_config)
    callback = HttpOcrCallback(callback_config)
    try:
        consumer.start()
    except Exception:
        storage.close()
        callback.close()
        raise

    deps = build_pipeline_deps(
        storage=storage,
        antivirus=antivirus,
        engine=resolved.engine,
        scratch_dir=Path(config.scratch_dir),
        render_binary=render_binary,
        languages=resolved.languages,
        environ=environ,
        logger=log,
        limits=config.limits,
    )
    return Runtime(
        consumer=consumer,
        deps=deps,
        callback=callback,
        engine_kind=resolved.kind,
        closers=[storage],
    )


__all__ = [
    "ENGINE_KIND_ENV",
    "AdaptersUnavailableError",
    "EngineKind",
    "ResolvedEngine",
    "Runtime",
    "build_ocr_engine",
    "build_pipeline_deps",
    "build_runtime",
]

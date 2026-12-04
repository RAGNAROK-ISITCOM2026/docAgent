"""The `docagent.ocr` consumer: one job at a time, hard caps, and a liveness heartbeat.

Concurrency is **1**. That is not a placeholder to be tuned by whoever finds the queue slow: the
host has 8 GB of RAM, 4 vCPU, no GPU, and the API keeps CPU priority. A second concurrent OCR
slot is allowed only after a real benchmark on French, Modern Standard Arabic and bilingual
corpora shows peak RSS still leaves ≥ 1 GB system RAM free. Until then a configuration asking
for more is a startup error, not a warning.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Self

from docagent_shared.ports import ClockPort, LoggerPort
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import JobContractError, OcrWorkerError, WorkerConfigError
from .ir import OcrStatus
from .jobs import OcrJob
from .logs import NullLogger, StderrJsonLogger
from .pipeline import PipelineDeps, PipelineResult, SystemClock, run_pipeline
from .ports import ConsumerPort, OcrCallbackPort, QueueMessage
from .review import ReviewThresholds
from .validation import MIB, ValidationLimits

# Must equal the routing key the API publishes with. `services/api/app/jobs/routing.py:ROUTES`
# is the single source of truth and names JobKind.OCR as
#   Route(exchange="docagent.ocr.v1", routing_key="ocr.extract")
# and the broker topology (scripts/broker-topology.sh) declares a queue of that name bound to
# that exchange. The previous default, "docagent.ocr", is bound to no exchange at all: a worker
# started on it consumed an empty queue forever while jobs accumulated in the bound one, and
# nothing on either side logged an error. Changing one of these three names means changing all
# three.
DEFAULT_QUEUE = "ocr.extract"
DEFAULT_HEARTBEAT_PATH = "/scratch/healthz"
DEFAULT_SCRATCH_DIR = "/scratch"

# The orchestrator's liveness probe reads the heartbeat file; anything slower than this and a
# worker wedged inside a single long page would look healthy.
MAX_HEARTBEAT_INTERVAL_SECONDS = 30.0

# Failures worth another attempt: transient infrastructure, not a verdict about the document.
RETRYABLE_ERROR_CODES = frozenset(
    {
        "source_unreadable",
        "ocr_page_failed",
        "ocr_engine_unavailable",
        "storage_unavailable",
        # A 403 from the gateway. Retryable not because a retry re-signs correctly, but because
        # the fault is this deployment's credential or region and an operator corrects it -- the
        # alternative is dropping a deposit that was never the problem. See
        # `objectstore.StorageAccessDeniedError`.
        "storage_access_denied",
    }
)


class WorkerConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    queue: str = DEFAULT_QUEUE
    concurrency: int = Field(default=1, ge=1)
    prefetch: int = Field(default=1, ge=1)
    max_attempts: int = Field(default=3, ge=1)
    heartbeat_path: Path = Path(DEFAULT_HEARTBEAT_PATH)
    heartbeat_interval_seconds: float = Field(default=15.0, gt=0.0)
    scratch_dir: Path = Path(DEFAULT_SCRATCH_DIR)
    poll_timeout_seconds: float = Field(default=5.0, gt=0.0)
    limits: ValidationLimits = ValidationLimits()
    thresholds: ReviewThresholds = ReviewThresholds()

    @model_validator(mode="after")
    def _budget_invariants(self) -> Self:
        if self.concurrency != 1 or self.prefetch != 1:
            raise WorkerConfigError(
                "worker-ocr runs at concurrency 1 until a VPS benchmark says otherwise",
                concurrency=self.concurrency,
                prefetch=self.prefetch,
            )
        if self.heartbeat_interval_seconds > MAX_HEARTBEAT_INTERVAL_SECONDS:
            raise WorkerConfigError(
                "heartbeat interval exceeds the liveness budget",
                heartbeat_interval_seconds=self.heartbeat_interval_seconds,
            )
        return self

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        environ = os.environ if env is None else env

        def integer(name: str, default: int) -> int:
            raw = environ.get(name)
            if raw is None or not raw.strip():
                return default
            try:
                return int(raw)
            except ValueError:
                raise WorkerConfigError("not an integer", env_var=name) from None

        def number(name: str, default: float) -> float:
            raw = environ.get(name)
            if raw is None or not raw.strip():
                return default
            try:
                return float(raw)
            except ValueError:
                raise WorkerConfigError("not a number", env_var=name) from None

        def first_integer(names: tuple[str, ...], default: int) -> int:
            # compose sets OCR_CONCURRENCY / RABBITMQ_PREFETCH; the WORKER_* names are aliases.
            # Reading only one family would let the deployed stack raise concurrency silently,
            # which is the single setting that must never move without a benchmark.
            for name in names:
                if environ.get(name, "").strip():
                    return integer(name, default)
            return default

        limits = ValidationLimits(
            max_bytes=integer("OCR_MAX_BYTES", 50 * MIB),
            max_pages=integer("OCR_MAX_PAGES", 300),
            max_duration_seconds=integer("OCR_MAX_DURATION_SECONDS", 900),
        )
        try:
            return cls(
                queue=environ.get("OCR_QUEUE", DEFAULT_QUEUE),
                concurrency=first_integer(("OCR_CONCURRENCY", "WORKER_CONCURRENCY"), 1),
                prefetch=first_integer(("RABBITMQ_PREFETCH", "WORKER_PREFETCH"), 1),
                max_attempts=integer("OCR_MAX_ATTEMPTS", 3),
                heartbeat_path=Path(environ.get("WORKER_HEARTBEAT_PATH", DEFAULT_HEARTBEAT_PATH)),
                heartbeat_interval_seconds=number("WORKER_HEARTBEAT_INTERVAL_SECONDS", 15.0),
                scratch_dir=Path(environ.get("WORKER_SCRATCH_DIR", DEFAULT_SCRATCH_DIR)),
                limits=limits,
            )
        except WorkerConfigError:
            raise
        except Exception:  # noqa: BLE001 - any config parse error is a startup refusal;
            # the original message would echo the offending environment value.
            raise WorkerConfigError("worker configuration rejected") from None

    def log_fields(self) -> dict[str, object]:
        return {
            "queue": self.queue,
            "concurrency": self.concurrency,
            "prefetch": self.prefetch,
            "max_pages": self.limits.max_pages,
            "max_duration_seconds": self.limits.max_duration_seconds,
            "size_bytes": self.limits.max_bytes,
            "heartbeat_interval_seconds": self.heartbeat_interval_seconds,
        }


class Heartbeat:
    """Writes a small JSON liveness file atomically. Identifiers and counters only.

    Both modes are supported on purpose: `maybe_touch` keeps the file fresh between pages, and
    `start()` runs a daemon thread so a single slow page cannot make a live worker look dead.
    """

    def __init__(
        self,
        path: Path,
        *,
        interval_seconds: float = 15.0,
        clock: ClockPort | None = None,
    ) -> None:
        if interval_seconds <= 0 or interval_seconds > MAX_HEARTBEAT_INTERVAL_SECONDS:
            raise WorkerConfigError(
                "heartbeat interval outside the liveness budget",
                heartbeat_interval_seconds=interval_seconds,
            )
        self.path = path
        self.interval_seconds = interval_seconds
        self._clock = clock or SystemClock()
        self._last: datetime | None = None
        self._state = "starting"
        self._counters: dict[str, int] = {"jobs_done": 0, "jobs_failed": 0}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def last_touch(self) -> datetime | None:
        return self._last

    def set_state(self, state: str, **counters: int) -> None:
        with self._lock:
            self._state = state
            self._counters.update(counters)

    def due(self) -> bool:
        if self._last is None:
            return True
        age = (self._clock.now() - self._last).total_seconds()
        return age >= self.interval_seconds

    def touch(self, state: str | None = None, **counters: int) -> None:
        if state is not None or counters:
            self.set_state(state or self._state, **counters)
        now = self._clock.now()
        with self._lock:
            payload = {
                "ts": now.isoformat(),
                "state": self._state,
                "pid": os.getpid(),
                "interval_seconds": self.interval_seconds,
                **self._counters,
            }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        temporary.replace(self.path)  # atomic: a probe never reads a half-written file
        self._last = now

    def maybe_touch(self, state: str | None = None, **counters: int) -> bool:
        if not self.due():
            if state is not None or counters:
                self.set_state(state or self._state, **counters)
            return False
        self.touch(state, **counters)
        return True

    def start(self) -> None:
        if self._thread is not None:
            return
        self.touch()
        thread = threading.Thread(target=self._loop, name="ocr-heartbeat", daemon=True)
        self._thread = thread
        thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=self.interval_seconds + 1.0)
            self._thread = None

    def _loop(self) -> None:
        # Half the interval: the file is always fresher than the probe's tolerance.
        while not self._stop.wait(self.interval_seconds / 2):
            try:
                self.touch()
            except OSError:
                # A full or read-only tmpfs must not kill the worker; the probe will notice.
                continue


@dataclass(frozen=True, slots=True)
class JobOutcome:
    status: OcrStatus
    error_code: str | None
    requeue: bool
    result: PipelineResult | None = None

    def log_fields(self) -> dict[str, object]:
        return {
            "status": self.status.value,
            "error_code": self.error_code,
            "requeue": self.requeue,
        }


class OcrWorker:
    """Consumes one message at a time. Ack on a decided outcome, nack on a retryable failure."""

    def __init__(
        self,
        config: WorkerConfig,
        deps: PipelineDeps,
        *,
        heartbeat: Heartbeat | None = None,
        callback: OcrCallbackPort | None = None,
        logger: LoggerPort | None = None,
    ) -> None:
        self.config = config
        self.deps = deps
        self.logger = logger or getattr(deps, "logger", None) or NullLogger()
        self.heartbeat = heartbeat or Heartbeat(
            config.heartbeat_path,
            interval_seconds=config.heartbeat_interval_seconds,
            clock=getattr(deps, "clock", None) or SystemClock(),
        )
        self.callback = callback
        self.jobs_done = 0
        self.jobs_failed = 0
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def handle_job(self, job: OcrJob) -> JobOutcome:
        # Heartbeat between pages: a 200-page document must not look like a dead worker.
        # maybe_touch's "did it write" bool is of no interest to the pipeline callback.
        def on_page(page: int, total: int) -> None:
            self.heartbeat.maybe_touch("processing", jobs_done=self.jobs_done)

        result = run_pipeline(
            job,
            self.deps,
            limits=self.config.limits,
            thresholds=self.config.thresholds,
            on_page=on_page,
        )
        if self.callback is not None and result.wire_status is None:
            # A quarantined document has no representation in the route's status vocabulary, and
            # inventing one is the one thing that must not happen here: `_document_state`'s
            # fallback branch returns READY, so a mapped-through quarantine could mark an
            # unscanned document ready. The outcome stands and the gap is named.
            self.logger.error(
                "ocr.callback_refused",
                **job.log_fields(),
                error_code="status_not_representable",
            )
        elif self.callback is not None:
            try:
                # `job.log_fields()` is the PORT's input, not the wire body: the adapter needs
                # `document_id` and `version_id` from it to build the request path. Projecting it
                # onto the route's envelope is `callback._body`'s job, and that is where the
                # shape was wrong -- see the note there.
                self.callback.report(job.log_fields() | {"payload": result.callback_payload()})
            except Exception:  # noqa: BLE001 - an unreachable API must not lose the job
                # outcome; the error code is logged and the outcome still returned.
                self.logger.error(
                    "ocr.callback_failed", **job.log_fields(), error_code="callback_unavailable"
                )
        requeue = (
            result.status is OcrStatus.FAILED
            and job.attempt < self.config.max_attempts
            and (result.error_code in RETRYABLE_ERROR_CODES)
        )
        if result.status is OcrStatus.FAILED:
            self.jobs_failed += 1
        else:
            self.jobs_done += 1
        return JobOutcome(
            status=result.status,
            error_code=result.error_code,
            requeue=requeue,
            result=result,
        )

    def handle_message(self, message: QueueMessage) -> JobOutcome:
        """Parse and run one delivery. A contract violation is never requeued: it goes to the
        DLQ, because replaying a malformed message only replays the bug."""
        try:
            job = OcrJob.from_bytes(message.body)
        except JobContractError as exc:
            self.logger.error(
                "ocr.job_rejected", error_code=exc.code, queue=self.config.queue, **exc.details
            )
            self.jobs_failed += 1
            return JobOutcome(status=OcrStatus.FAILED, error_code=exc.code, requeue=False)
        try:
            return self.handle_job(job)
        except OcrWorkerError as exc:
            self.logger.error("ocr.failed", **job.log_fields(), error_code=exc.code)
            self.jobs_failed += 1
            return JobOutcome(status=OcrStatus.FAILED, error_code=exc.code, requeue=False)
        except Exception:  # noqa: BLE001 - last line of defence for one delivery.
            # Unknown failure: the code only, never the exception text, which may quote content.
            self.logger.error("ocr.failed", **job.log_fields(), error_code="unhandled_worker_error")
            self.jobs_failed += 1
            return JobOutcome(
                status=OcrStatus.FAILED, error_code="unhandled_worker_error", requeue=False
            )

    def run(self, consumer: ConsumerPort, *, max_messages: int | None = None) -> int:
        """Serial consume loop. Returns the number of messages handled."""
        handled = 0
        self.heartbeat.touch("idle", jobs_done=self.jobs_done, jobs_failed=self.jobs_failed)
        while not self._stop.is_set():
            if max_messages is not None and handled >= max_messages:
                break
            message = consumer.next_message(timeout_seconds=self.config.poll_timeout_seconds)
            if message is None:
                self.heartbeat.maybe_touch(
                    "idle", jobs_done=self.jobs_done, jobs_failed=self.jobs_failed
                )
                if max_messages is not None:
                    break
                continue
            self.heartbeat.touch("processing", jobs_done=self.jobs_done)
            outcome = self.handle_message(message)
            handled += 1
            if outcome.requeue:
                consumer.nack(message.delivery_tag, requeue=True)
            elif outcome.status is OcrStatus.FAILED:
                consumer.nack(message.delivery_tag, requeue=False)  # -> ocr.jobs.dlq
            else:
                consumer.ack(message.delivery_tag)
            self.heartbeat.touch("idle", jobs_done=self.jobs_done, jobs_failed=self.jobs_failed)
        return handled


def _install_stop_handlers(worker: OcrWorker, logger: LoggerPort) -> None:
    """SIGTERM and SIGINT ask the loop to stop *after* the page in flight.

    The container's `stop_grace_period` is 60s precisely so a job can finish instead of being
    orphaned half-extracted, so the signal sets a flag rather than killing the process.
    """
    import signal

    def handle(signum: int, _frame: object) -> None:
        logger.info("ocr.stop_requested", state="stopping")
        worker.stop()

    for name in ("SIGTERM", "SIGINT"):
        number = getattr(signal, name, None)
        if number is None:  # pragma: no cover - both exist on Linux
            continue
        try:
            signal.signal(number, handle)
        except (OSError, ValueError):  # pragma: no cover - only outside the main thread
            continue


def main(argv: list[str] | None = None) -> int:
    """Entry point for the container. Exits non-zero rather than running degraded.

    The order is the contract: validate the configuration, prove the heartbeat is writable, bind
    every adapter, and only then consume. `runtime.build_runtime` refuses when any required
    adapter is absent, so this returns `EX_CONFIG` instead of starting a worker that would
    silently process nothing — and, in the antivirus case, instead of starting one that could
    process a document with no scanner at all.

    Exit codes: 0 a clean stop, 78 (`EX_CONFIG`) a configuration or adapter refusal, 75
    (`EX_TEMPFAIL`) a broker or infrastructure failure mid-run, which the orchestrator should
    restart rather than treat as a bad image.
    """
    logger = StderrJsonLogger()
    try:
        config = WorkerConfig.from_env()
    except WorkerConfigError as exc:
        logger.error("ocr.config_invalid", error_code=exc.code, **exc.details)
        return 78  # EX_CONFIG
    logger.info("ocr.worker_starting", **config.log_fields())
    try:
        heartbeat = Heartbeat(
            config.heartbeat_path, interval_seconds=config.heartbeat_interval_seconds
        )
        heartbeat.touch("starting")
    except (WorkerConfigError, OSError):
        logger.error("ocr.heartbeat_unavailable", error_code="heartbeat_unavailable")
        return 78

    from .runtime import build_runtime

    try:
        runtime = build_runtime(config, logger=logger)
    except WorkerConfigError as exc:
        # `AdaptersUnavailableError` reports `runtime_adapters_unavailable` and the NAMES of the
        # absent variables. No value of any of them is ever logged.
        logger.error("ocr.adapters_unavailable", error_code=exc.code, **exc.details)
        return 78
    except OcrWorkerError as exc:
        logger.error("ocr.adapters_unavailable", error_code=exc.code, **exc.details)
        return 78

    worker = OcrWorker(
        config,
        runtime.deps,
        heartbeat=heartbeat,
        callback=runtime.callback,
        logger=logger,
    )
    _install_stop_handlers(worker, logger)
    heartbeat.start()
    logger.info("ocr.worker_ready", **config.log_fields(), **runtime.log_fields())
    exit_code = 0
    try:
        worker.run(runtime.consumer)
    except OcrWorkerError as exc:
        # Infrastructure, not configuration: the image is fine and a restart is the right
        # response, so this must not be reported as EX_CONFIG.
        logger.error("ocr.worker_failed", error_code=exc.code, **exc.details)
        exit_code = 75  # EX_TEMPFAIL
    finally:
        heartbeat.set_state("stopping")
        heartbeat.stop()
        runtime.close()
    logger.info(
        "ocr.worker_stopped",
        queue=config.queue,
        jobs_done=worker.jobs_done,
        jobs_failed=worker.jobs_failed,
    )
    return exit_code


__all__ = [
    "DEFAULT_HEARTBEAT_PATH",
    "DEFAULT_QUEUE",
    "MAX_HEARTBEAT_INTERVAL_SECONDS",
    "RETRYABLE_ERROR_CODES",
    "Heartbeat",
    "JobOutcome",
    "OcrWorker",
    "WorkerConfig",
    "main",
]

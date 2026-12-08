"""`docagent-export-worker`: consume `export.render`, render, store through the API, settle.

Refuses to start (exit 78, names only) when:
  1. the runtime extra (`aio_pika`, `httpx`) is not installed;
  2. `RABBITMQ_URL` or `INTERNAL_API_URL` is unset;
  3. the heartbeat interval is outside the liveness budget.

Same image as worker-agent, separate container (`worker-export` in compose): it holds no LLM key,
no egress and no database grant. Its only peers are RabbitMQ and the API's `/internal/v1/exports`,
which it reaches as `INTERNAL_API_SERVICE_ID` (default `worker-export`, which must be in the API's
`API_INTERNAL_EXPORT_SERVICE_IDS`).

Liveness: the heartbeat file is touched on every poll of the broker, so a wedged render or a
wedged consumer stops it, which a background thread touching it regardless would hide.
"""

from __future__ import annotations

import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path
from types import FrameType
from typing import Any

from docagent_shared.errors import DocAgentError

from orchestrator.adapters import AmqpConsumer, AmqpSettings, InternalApiClient, InternalApiSettings
from orchestrator.adapters.availability import AdapterUnavailable, require_client
from orchestrator.adapters.clock import SystemClock
from orchestrator.consumer import DEFAULT_HEARTBEAT_PATH, Heartbeat
from orchestrator.errors import WorkerConfigError
from orchestrator.logs import StderrJsonLogger

from .adapters import (
    InternalArtifactSink,
    InternalExportLedger,
    InternalExportSource,
    InternalExportSourceDocument,
)
from .jobs import DEFAULT_QUEUE, ExportJobWorker

EX_CONFIG = 78
EX_OK = 0

ENV_BROKER_URL = "RABBITMQ_URL"
ENV_INTERNAL_API_URL = "INTERNAL_API_URL"
ENV_INTERNAL_API_SERVICE_ID = "INTERNAL_API_SERVICE_ID"
ENV_QUEUE = "EXPORT_JOBS_QUEUE"
ENV_HEARTBEAT_PATH = "WORKER_HEARTBEAT_PATH"
ENV_HEARTBEAT_INTERVAL = "WORKER_HEARTBEAT_INTERVAL_SECONDS"
DEFAULT_SERVICE_ID = "worker-export"
REQUIRED_ENV: tuple[str, ...] = (ENV_BROKER_URL, ENV_INTERNAL_API_URL)
RUNTIME_CLIENTS: tuple[str, ...] = ("aio_pika", "httpx")


def _refuse(message: str) -> int:
    # stderr only, names and codes only: a rejected value is never echoed.
    sys.stderr.write(f"docagent-export-worker: {message}\n")
    return EX_CONFIG


def missing_env(env: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(name for name in REQUIRED_ENV if not (env.get(name) or "").strip())


def missing_runtime_clients() -> tuple[str, ...]:
    absent: list[str] = []
    for name in RUNTIME_CLIENTS:
        try:
            require_client(name)
        except AdapterUnavailable:
            absent.append(name)
    return tuple(absent)


def build_heartbeat(env: Mapping[str, str]) -> Heartbeat:
    """Raises `WorkerConfigError` for an interval outside the liveness budget, or a non-number."""
    raw = (env.get(ENV_HEARTBEAT_INTERVAL) or "15").strip()
    try:
        interval = float(raw)
    except ValueError:
        raise WorkerConfigError(
            "heartbeat interval is not a number", setting=ENV_HEARTBEAT_INTERVAL
        ) from None
    path = Path(env.get(ENV_HEARTBEAT_PATH) or DEFAULT_HEARTBEAT_PATH)
    return Heartbeat(path, interval_seconds=interval)


class HeartbeatConsumer:
    """`ConsumerPort` that stamps the liveness file on every poll, then delegates."""

    def __init__(self, inner: Any, heartbeat: Heartbeat) -> None:
        self._inner = inner
        self._heartbeat = heartbeat

    def next_message(self, *, timeout_seconds: float) -> Any:
        self._heartbeat.maybe_touch("idle")
        return self._inner.next_message(timeout_seconds=timeout_seconds)

    def ack(self, delivery_tag: str) -> None:
        self._inner.ack(delivery_tag)

    def nack(self, delivery_tag: str, *, requeue: bool) -> None:
        self._inner.nack(delivery_tag, requeue=requeue)


def main(argv: list[str] | None = None) -> int:
    """Validate, wire, consume. EX_CONFIG for every refusal, EX_OK after a clean stop."""
    del argv
    env = os.environ
    absent = missing_runtime_clients()
    if absent:
        return _refuse("runtime extra not installed (missing: " + ", ".join(absent) + ")")
    unset = missing_env(env)
    if unset:
        return _refuse("required configuration missing (" + ", ".join(unset) + ")")
    try:
        heartbeat = build_heartbeat(env)
    except WorkerConfigError as exc:
        return _refuse(f"configuration invalid ({exc.code})")

    logger = StderrJsonLogger(service="worker-export")
    queue = (env.get(ENV_QUEUE) or DEFAULT_QUEUE).strip()
    startup = {
        "queue": queue,
        "service_id": env.get(ENV_INTERNAL_API_SERVICE_ID) or DEFAULT_SERVICE_ID,
    }
    try:
        return consume(env, logger=logger, heartbeat=heartbeat, queue=queue, startup=startup)
    except AdapterUnavailable as exc:
        logger.error("worker.startup_refused", error_code=exc.code, **startup)
        return _refuse(f"runtime adapter unavailable ({exc.code})")
    except DocAgentError as exc:
        logger.error("worker.startup_refused", error_code=exc.code, **startup)
        return _refuse(f"startup failed ({exc.code})")


def consume(
    env: Mapping[str, str],
    *,
    logger: StderrJsonLogger,
    heartbeat: Heartbeat,
    queue: str,
    startup: Mapping[str, object],
) -> int:
    api = InternalApiClient(
        InternalApiSettings(
            base_url=env[ENV_INTERNAL_API_URL],
            service_id=env.get(ENV_INTERNAL_API_SERVICE_ID) or DEFAULT_SERVICE_ID,
        ),
        logger=logger,
    )
    try:
        source = InternalExportSource(api, logger=logger)
        worker = ExportJobWorker(
            results=source,
            acl=source,
            sink=InternalArtifactSink(api),
            ledger=InternalExportLedger(api, logger=logger),
            logger=logger,
            clock=SystemClock(),
            sources=InternalExportSourceDocument(api),
        )
        broker = AmqpConsumer(
            AmqpSettings(url=env[ENV_BROKER_URL], queue=queue, prefetch=1), logger=logger
        )
        _install_signal_handlers(worker, logger, startup)
        with broker:
            heartbeat.touch("idle")
            logger.info("worker.started", **startup)
            worker.run(HeartbeatConsumer(broker, heartbeat))
            logger.info(
                "worker.stopped",
                exports_done=worker.exports_done,
                exports_failed=worker.exports_failed,
                **startup,
            )
    finally:
        api.close()
    return EX_OK


def _install_signal_handlers(
    worker: ExportJobWorker, logger: StderrJsonLogger, startup: Mapping[str, object]
) -> None:
    """SIGTERM finishes the export in flight; it never abandons a half-stored artefact."""

    def stop(signum: int, frame: FrameType | None) -> None:
        del signum, frame
        logger.info("worker.shutdown_requested", **startup)
        worker.stop()

    for received in (signal.SIGTERM, signal.SIGINT):
        signal.signal(received, stop)


if __name__ == "__main__":
    raise SystemExit(main())

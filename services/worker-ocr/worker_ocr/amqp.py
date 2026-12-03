"""`ConsumerPort` over RabbitMQ, with concurrency 1 enforced at the transport.

`worker.OcrWorker.run` is a synchronous serial loop and aio-pika is asynchronous, so a private
event loop runs on one daemon thread and every call is marshalled onto it. That is deliberate:
an async consume loop would let a second delivery start while a page is being recognised, and
concurrency 1 is a capacity contract on this host rather than a tuning knob (ADR 0003).

Three properties the pipeline depends on:

* **The queue is declared passively.** This worker never creates it. Declaring it here would
  silently produce a queue with no `x-dead-letter-exchange`, and `nack(requeue=False)` would
  then *discard* every failed job instead of routing it to `ocr.jobs.dlq`. A missing queue is a
  startup refusal, not something to fix by inventing one.
* **One unacknowledged delivery at a time.** `basic.qos(prefetch=1)` is set, and a second
  `next_message` before the first is settled is refused as a programming error rather than
  tolerated.
* **The broker URI is a credential.** It is never logged, never placed in an error, and never
  read back out of this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Self

from .errors import OcrWorkerError, WorkerConfigError
from .ports import QueueMessage

URL_ENV = "RABBITMQ_URL"
QUEUE_ENV = "OCR_QUEUE"
PREFETCH_ENV = "RABBITMQ_PREFETCH"

DEFAULT_QUEUE = "docagent.ocr"
DEFAULT_CONNECT_TIMEOUT_SECONDS = 30.0

# Above this many consecutive broker failures the worker stops rather than spinning on a queue
# it cannot read. The container's restart policy is the right recovery; a loop that logs nothing
# and processes nothing is not.
MAX_CONSECUTIVE_FAILURES = 5


class BrokerUnavailableError(OcrWorkerError):
    code = "broker_unavailable"


@dataclass(frozen=True, slots=True)
class AmqpConfig:
    """`url` is a credential: this class exposes no log field that could carry it."""

    url: str
    queue: str = DEFAULT_QUEUE
    prefetch: int = 1
    connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        if self.prefetch != 1:
            raise WorkerConfigError(
                "worker-ocr consumes with prefetch 1 until a VPS benchmark says otherwise",
                prefetch=self.prefetch,
            )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self | None:
        """Build a configuration, or return None when no broker is configured."""
        environ = os.environ if env is None else env
        url = environ.get(URL_ENV, "").strip()
        if not url:
            return None
        raw_prefetch = environ.get(PREFETCH_ENV, "").strip()
        try:
            prefetch = int(raw_prefetch) if raw_prefetch else 1
        except ValueError:
            raise WorkerConfigError("not an integer", env_var=PREFETCH_ENV) from None
        return cls(
            url=url,
            queue=environ.get(QUEUE_ENV, "").strip() or DEFAULT_QUEUE,
            prefetch=prefetch,
        )

    def log_fields(self) -> dict[str, object]:
        return {"queue": self.queue, "prefetch": self.prefetch}


class AmqpConsumer:
    """`ConsumerPort` over aio-pika, driven from the synchronous consume loop."""

    def __init__(self, config: AmqpConfig) -> None:
        self._config = config
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._connection: Any = None
        self._channel: Any = None
        self._queue: Any = None
        self._pending: dict[str, Any] = {}
        self._failures = 0

    # -------------------------------------------------------------------- lifecycle

    def start(self) -> None:
        """Open the connection and bind to the existing queue. Raises if either is impossible."""
        if self._loop is not None:
            return
        ready = threading.Event()
        loop_box: list[asyncio.AbstractEventLoop] = []

        def run_loop() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop_box.append(loop)
            ready.set()
            loop.run_forever()

        thread = threading.Thread(target=run_loop, name="ocr-amqp", daemon=True)
        thread.start()
        if not ready.wait(timeout=self._config.connect_timeout_seconds) or not loop_box:
            raise BrokerUnavailableError("could not start the broker event loop")
        self._thread, self._loop = thread, loop_box[0]
        try:
            self._await(self._connect(), timeout=self._config.connect_timeout_seconds)
        except Exception:
            self.close()
            raise

    async def _connect(self) -> None:
        import aio_pika

        self._connection = await aio_pika.connect_robust(
            self._config.url, timeout=self._config.connect_timeout_seconds
        )
        self._channel = await self._connection.channel(publisher_confirms=False)
        # One unacknowledged delivery. The serial loop guarantees it too, but a transport-level
        # limit is what survives a future refactor of that loop.
        await self._channel.set_qos(prefetch_count=self._config.prefetch)
        # `ensure=True` is a *passive* declare: it asserts the queue exists with the arguments
        # infra created it with, and fails when it does not. It never creates one.
        self._queue = await self._channel.get_queue(self._config.queue, ensure=True)

    def _await(self, coroutine: Any, *, timeout: float) -> Any:
        loop = self._loop
        if loop is None:
            raise BrokerUnavailableError("consumer was not started")
        future = asyncio.run_coroutine_threadsafe(coroutine, loop)
        try:
            return future.result(timeout=timeout)
        except TimeoutError:
            future.cancel()
            raise
        except Exception:  # noqa: BLE001 - aio-pika's messages quote the URI, which is a
            # credential. Only a typed error with a stable code crosses this boundary, and the
            # cause is dropped so no traceback frame can carry the URI into a log.
            raise BrokerUnavailableError("broker operation failed") from None

    def close(self) -> None:
        """Close the channel, the connection and the loop thread. Safe to call twice."""
        loop = self._loop
        if loop is not None:
            # Suppressed, not logged: a close over an already-dead socket is the normal shape of
            # shutdown, and the loop must still be stopped afterwards either way.
            with contextlib.suppress(Exception):
                if self._connection is not None:
                    asyncio.run_coroutine_threadsafe(self._connection.close(), loop).result(
                        timeout=10.0
                    )
            loop.call_soon_threadsafe(loop.stop)
        thread = self._thread
        if thread is not None:
            thread.join(timeout=10.0)
        self._loop = self._thread = self._connection = self._channel = self._queue = None
        self._pending.clear()

    # ----------------------------------------------------------------- ConsumerPort

    def next_message(self, *, timeout_seconds: float) -> QueueMessage | None:
        """One delivery, or None when the queue is empty within `timeout_seconds`.

        `basic.get` rather than a push consumer: the pull model *is* the serial loop, so no
        in-process buffer can hold a second job while a page is being recognised.
        """
        if self._queue is None:
            raise BrokerUnavailableError("consumer was not started")
        if self._pending:
            # Settling the previous delivery before asking for the next is the invariant the DLQ
            # routing depends on. Tolerating a breach would lose an ack.
            raise WorkerConfigError(
                "a delivery is still unacknowledged", prefetch=self._config.prefetch
            )
        try:
            message = self._await(
                self._queue.get(no_ack=False, fail=False, timeout=timeout_seconds),
                timeout=timeout_seconds + 5.0,
            )
        except (TimeoutError, BrokerUnavailableError):
            self._failures += 1
            if self._failures >= MAX_CONSECUTIVE_FAILURES:
                raise BrokerUnavailableError(
                    "broker unreachable for consecutive polls", attempt=self._failures
                ) from None
            return None
        self._failures = 0
        if message is None:
            return None
        tag = str(message.delivery_tag)
        self._pending[tag] = message
        return QueueMessage(
            delivery_tag=tag, body=bytes(message.body), redelivered=bool(message.redelivered)
        )

    def ack(self, delivery_tag: str) -> None:
        message = self._pending.pop(delivery_tag, None)
        if message is None:
            raise WorkerConfigError("unknown delivery tag")
        self._await(message.ack(), timeout=30.0)

    def nack(self, delivery_tag: str, *, requeue: bool) -> None:
        """`requeue=False` dead-letters to `ocr.jobs.dlq` through the queue's own policy."""
        message = self._pending.pop(delivery_tag, None)
        if message is None:
            raise WorkerConfigError("unknown delivery tag")
        self._await(message.nack(requeue=requeue), timeout=30.0)


__all__ = [
    "DEFAULT_CONNECT_TIMEOUT_SECONDS",
    "DEFAULT_QUEUE",
    "MAX_CONSECUTIVE_FAILURES",
    "PREFETCH_ENV",
    "QUEUE_ENV",
    "URL_ENV",
    "AmqpConfig",
    "AmqpConsumer",
    "BrokerUnavailableError",
]

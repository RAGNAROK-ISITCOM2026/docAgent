"""`ConsumerPort` over AMQP, with the async client bridged to the port's synchronous shape.

`ConsumerPort` is synchronous because the whole run is: the graph, the agents and the renderers
are ordinary blocking Python, and making them async would buy nothing on a worker whose
concurrency cap is 2. `aio-pika` is an asyncio client, so this adapter owns one event loop on a
background thread and blocks on it. That is the only such bridge in the unit, and it is confined
to this file.

Prefetch is 1 and not negotiable here. `ConsumerConfig` already refuses anything else, for the
reason named there: prefetch > 1 holds unacknowledged runs in this process while the graph's
admission gate refuses them, which converts back-pressure into silently redelivered work.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from typing import Any, Self

from docagent_shared.ports import LoggerPort

from ..ports import QueueMessage
from .availability import AdapterUnavailable, require_client

DEFAULT_QUEUE = "docagent.agent.runs"

# Bounded: a worker that hangs on startup is indistinguishable from one that is wedged.
CONNECT_TIMEOUT_SECONDS = 15.0
SETTLE_TIMEOUT_SECONDS = 10.0
SHUTDOWN_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class AmqpSettings:
    """Broker settings. `url` holds a credential, so it is never logged and never in a repr."""

    url: str
    queue: str = DEFAULT_QUEUE
    prefetch: int = 1

    def __repr__(self) -> str:
        # The AMQP URI carries a password. Only the shape of the configuration is printable.
        return f"AmqpSettings(queue={self.queue!r}, prefetch={self.prefetch}, url=<redacted>)"

    def __str__(self) -> str:
        return self.__repr__()

    def log_fields(self) -> dict[str, object]:
        return {"queue": self.queue, "prefetch": self.prefetch}


class AmqpConsumer:
    """One queue, one unacknowledged delivery at a time, explicit ack/nack.

    Satisfies `ConsumerPort`. Deliveries are held by `delivery_tag` so `ack`/`nack` can reach the
    original message object, and each entry is removed as the delivery is settled — an unbounded
    map would be a slow leak in a long-running worker.
    """

    def __init__(self, settings: AmqpSettings, *, logger: LoggerPort) -> None:
        require_client("aio_pika")
        if settings.prefetch != 1:
            # Mirrors ConsumerConfig's own refusal, because this adapter can be built directly.
            raise AdapterUnavailable("runtime_adapter_unavailable", reason="prefetch_must_be_one")
        self._settings = settings
        self._logger = logger
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="amqp-io", daemon=True)
        self._connection: Any | None = None
        self._channel: Any | None = None
        self._queue: Any | None = None
        self._inflight: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._started = False

    # ------------------------------------------------------------------ lifecycle

    def _submit(self, coro: Any, *, timeout: float) -> Any:
        """Run a coroutine on the adapter's loop and block for it. Always with a timeout."""
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    def start(self) -> None:
        """Connect, set QoS to 1 and resolve the queue. Declares nothing: `infra/` owns topology.

        A worker that declares its own queue can declare it with the wrong durability, the wrong
        dead-letter target or the wrong TTL, and the first symptom is a lost run. Resolving an
        existing queue means a missing one is a startup error rather than a brand-new queue.
        """
        # Deliberately lazy; see the package docstring. The runtime extra may be absent.
        import aio_pika

        if self._started:
            return
        self._thread.start()

        async def connect() -> None:
            self._connection = await aio_pika.connect_robust(self._settings.url)
            self._channel = await self._connection.channel()
            await self._channel.set_qos(prefetch_count=self._settings.prefetch)
            self._queue = await self._channel.get_queue(self._settings.queue, ensure=True)

        try:
            self._submit(connect(), timeout=CONNECT_TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001 - the broker URL holds a credential and a client
            # exception message can quote it, so only the class name is reported.
            self._stop_loop()
            raise AdapterUnavailable(
                "runtime_adapter_unavailable",
                reason="broker_unreachable",
                error_class=type(exc).__name__,
            ) from None
        self._started = True
        self._logger.info("amqp.connected", **self._settings.log_fields())

    def close(self) -> None:
        """Close the channel and connection, then stop the loop. Safe to call twice."""
        if not self._started:
            self._stop_loop()
            return

        async def shutdown() -> None:
            if self._channel is not None:
                await self._channel.close()
            if self._connection is not None:
                await self._connection.close()

        try:
            self._submit(shutdown(), timeout=SHUTDOWN_TIMEOUT_SECONDS)
        except Exception:  # noqa: BLE001 - shutdown is best effort; the loop still stops below.
            self._logger.warn("amqp.close_failed", **self._settings.log_fields())
        finally:
            self._started = False
            self._stop_loop()
            self._logger.info("amqp.closed", **self._settings.log_fields())

    def _stop_loop(self) -> None:
        if self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread.is_alive():
            self._thread.join(timeout=SHUTDOWN_TIMEOUT_SECONDS)
        self._loop.close()

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------ ConsumerPort

    def next_message(self, *, timeout_seconds: float) -> QueueMessage | None:
        """One delivery, or None when the queue is empty. Never blocks past the timeout."""
        if self._queue is None:
            raise AdapterUnavailable("runtime_adapter_unavailable", reason="consumer_not_started")
        queue = self._queue

        async def get() -> Any:
            # fail=False: an empty queue is a normal poll result, not an exception.
            return await queue.get(no_ack=False, fail=False)

        # The inner wait is what the broker is given; the outer one keeps a stuck loop bounded.
        message = self._submit(
            asyncio.wait_for(get(), timeout=timeout_seconds), timeout=timeout_seconds + 1.0
        )
        if message is None:
            return None
        tag = str(message.delivery_tag)
        with self._lock:
            self._inflight[tag] = message
        # Only the raw bytes cross into the worker. `runs.AgentRunJob.from_bytes` is what decides
        # whether they are a legal `agent.runs` message; this adapter never inspects the payload.
        return QueueMessage(
            delivery_tag=tag,
            body=bytes(message.body),
            redelivered=bool(message.redelivered),
        )

    def _settle(self, delivery_tag: str) -> Any:
        with self._lock:
            message = self._inflight.pop(delivery_tag, None)
        if message is None:
            # Settling an unknown tag means the worker and this adapter disagree about what is in
            # flight. Loud, because acknowledging the wrong delivery loses a run.
            raise AdapterUnavailable("runtime_adapter_unavailable", reason="unknown_delivery_tag")
        return message

    def ack(self, delivery_tag: str) -> None:
        message = self._settle(delivery_tag)
        self._submit(message.ack(), timeout=SETTLE_TIMEOUT_SECONDS)

    def nack(self, delivery_tag: str, *, requeue: bool) -> None:
        """requeue=True returns the run to the durable queue; False dead-letters it."""
        message = self._settle(delivery_tag)
        self._submit(message.nack(requeue=requeue), timeout=SETTLE_TIMEOUT_SECONDS)

    @property
    def inflight_count(self) -> int:
        """Never exceeds the prefetch. Exposed so a test can assert the map is drained."""
        with self._lock:
            return len(self._inflight)


__all__ = [
    "CONNECT_TIMEOUT_SECONDS",
    "DEFAULT_QUEUE",
    "SETTLE_TIMEOUT_SECONDS",
    "SHUTDOWN_TIMEOUT_SECONDS",
    "AmqpConsumer",
    "AmqpSettings",
]

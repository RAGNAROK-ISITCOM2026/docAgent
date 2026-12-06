"""The Redis pub/sub **consumer** — notification transport only, never the source of truth.

`composition.RedisFanout` is the publish side; this is the read side that turns another replica's
publish into a frame on this process's connections. The split mirrors the rule the whole module is
built on: PostgreSQL is the durable journal, Redis is a transport that may be absent. A subscriber
outage therefore costs latency on another replica's events, not an event — a reconnecting client
replays the gap from the journal.

The channel is `rt:{tenant_id}:{run_id}`. `RealtimeHub.publish` re-validates the payload as an
`AguiEvent` and refuses a `run_id` that disagrees with the channel, so this class can stay a dumb
pump: a transport is not allowed to put a frame on a run it does not name.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..core.logging import StructuredLogger
from .subscriptions import RealtimeHub

_log = StructuredLogger()

_CHANNEL_PATTERN = "rt:*"


class RedisFanoutSubscriber:
    """Consume `rt:*` and route every message into this process's hub.

    `start()` is separate from construction because the composition root may run without a
    running event loop (the transport suite calls `wire()` from `asyncio.run`). Only the app
    lifespan starts it, so a test that never opens the lifespan owns no background task.
    """

    __slots__ = ("_hub", "_pubsub", "_retry_seconds", "_task", "_url")

    def __init__(self, url: str, hub: RealtimeHub, *, retry_seconds: float = 1.0) -> None:
        self._url = url
        self._hub = hub
        self._retry_seconds = retry_seconds
        self._task: asyncio.Task[None] | None = None
        self._pubsub: Any = None

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="realtime-fanout")

    async def _run(self) -> None:
        while True:
            try:
                import redis.asyncio as redis

                client = redis.from_url(self._url, decode_responses=True)
                pubsub = client.pubsub()
                self._pubsub = pubsub
                await pubsub.psubscribe(_CHANNEL_PATTERN)
                async for message in pubsub.listen():
                    if message.get("type") != "pmessage":
                        continue
                    channel = message.get("channel")
                    payload = message.get("data")
                    if isinstance(channel, str) and isinstance(payload, str):
                        self._hub.publish(channel, payload)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a transport outage is not a reason to die
                _log.warn("realtime.subscriber.degraded", reason_code="fanout_unavailable")
            finally:
                await self._release()
            # Back off rather than spin: an unreachable Redis must not become a CPU loop.
            await asyncio.sleep(self._retry_seconds)

    async def _release(self) -> None:
        pubsub = self._pubsub
        self._pubsub = None
        if pubsub is None:
            return
        try:
            await pubsub.punsubscribe(_CHANNEL_PATTERN)
        except Exception:  # noqa: BLE001 - the connection is already unusable
            _log.warn("realtime.subscriber.unsubscribe_failed", reason_code="fanout_unavailable")
        try:
            await pubsub.aclose()
        except Exception:  # noqa: BLE001
            _log.warn("realtime.subscriber.close_failed", reason_code="fanout_unavailable")

    async def close(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - shutdown must not fail on a dead socket
                _log.warn("realtime.subscriber.stop_failed", reason_code="fanout_unavailable")
        await self._release()


__all__ = ["RedisFanoutSubscriber"]

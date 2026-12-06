"""Bounded per-connection send queue.

A WebSocket is the one place a slow client can make the API hold memory on its behalf: the
producer keeps appending events, the socket keeps not draining them, and an unbounded queue turns
one idle tab into an OOM on an 8 GB host. The queue is therefore bounded, and a producer that
cannot enqueue is a **slow consumer** — the connection is closed with a resumable code rather than
allowed to grow.

The implementation is a deque plus an `asyncio.Event` stress-tested against the two things a bare
`asyncio.Queue` gets wrong here:

* `close()` must wake a consumer parked in `get()`. An `asyncio.Queue` has no such signal, and a
  sentinel `put` would need room the queue does not have precisely when it is full.
* `get()` must never lose a frame to a timeout race. Nothing cancels `get()` here: the caller
  parks on it indefinitely and liveness is driven by a separate heartbeat task.

`get()` returns `None` for "closed and empty". That is the only condition under which the sender
stops; a closed queue still hands over the frames it already holds, so a graceful close can flush.
"""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Final

# The same shape the router uses for replay (`SEND_QUEUE_LIMIT`): one bounded window for every
# frame a connection can hold, whatever its source.
DEFAULT_SEND_QUEUE_LIMIT: Final = 100


class SendQueue:
    """A bounded queue of outbound frames, writable without awaiting.

    `offer` never waits. A producer that finds the queue full must not block on the client, since
    the client may never read again; it records the drop and the hub closes the connection.
    Single-consumer: exactly one send loop per connection calls `get()`.
    """

    __slots__ = ("_closed", "_dropped", "_items", "_limit", "_ready")

    def __init__(self, limit: int = DEFAULT_SEND_QUEUE_LIMIT) -> None:
        if limit < 1:
            # A zero-length queue would drop the first event of every connection, which is not a
            # limit but a broken stream. Refuse at construction rather than in production.
            raise ValueError("send queue limit must be at least 1")
        self._items: deque[dict[str, object]] = deque()
        self._limit = limit
        self._closed = False
        self._dropped = 0
        self._ready = asyncio.Event()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def dropped(self) -> int:
        """Frames refused because the queue was full. Non-zero means a slow consumer."""
        return self._dropped

    @property
    def depth(self) -> int:
        return len(self._items)

    @property
    def capacity(self) -> int:
        return self._limit

    def offer(self, frame: dict[str, object]) -> bool:
        """Enqueue without waiting. `False` means the caller must treat this as a slow consumer."""
        if self._closed:
            return False
        if len(self._items) >= self._limit:
            self._dropped += 1
            return False
        self._items.append(frame)
        self._ready.set()
        return True

    async def get(self) -> dict[str, object] | None:
        """The next frame, or `None` once the queue is closed and drained."""
        while True:
            if self._items:
                return self._items.popleft()
            if self._closed:
                return None
            # Clear before re-checking so a `set()` racing this line still wakes us: `Event.set`
            # makes the following `wait()` return immediately.
            self._ready.clear()
            if self._items or self._closed:
                continue
            await self._ready.wait()

    def close(self) -> None:
        """Stop accepting frames and wake the consumer.

        Frames already queued stay readable so a graceful close can send them before the close
        frame. A slow-consumer close deliberately does not drain them: the client is not reading.
        """
        if self._closed:
            return
        self._closed = True
        self._ready.set()


__all__ = ["DEFAULT_SEND_QUEUE_LIMIT", "SendQueue"]

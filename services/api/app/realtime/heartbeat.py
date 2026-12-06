"""Heartbeat and idle-timeout arithmetic.

The socket has two clocks that are easy to conflate:

* **ping** — the server sends an application-level ping every `REALTIME_PING_INTERVAL` so a
  client and the proxies in front of it can tell a quiet run from a dead connection.
* **idle** — no frame from the client for `REALTIME_IDLE_TIMEOUT` means the peer is gone, and the
  connection is closed with a code that says "reconnect", not "something you sent was wrong".

Both are measured on a monotonic clock. Wall time is deliberately absent: an NTP step would either
fire every pending timeout at once or postpone one indefinitely, and neither is a heartbeat.
"""

from __future__ import annotations

from dataclasses import dataclass

# Close codes the client can distinguish. 1001 is "going away" (the peer did not answer); 1013 is
# "try again later" (resumable, and the client's reconnect is expected to succeed).
CLOSE_GOING_AWAY = 1001
CLOSE_POLICY_VIOLATION = 1008
CLOSE_TRY_AGAIN_LATER = 1013


@dataclass(slots=True)
class Heartbeat:
    """Per-connection liveness. Times are `time.monotonic()` values."""

    ping_interval: float
    idle_timeout: float
    last_activity: float
    last_ping: float

    def __post_init__(self) -> None:
        if self.ping_interval <= 0:
            raise ValueError("ping interval must be positive")
        if self.idle_timeout <= 0:
            raise ValueError("idle timeout must be positive")

    @classmethod
    def start(cls, *, ping_interval: float, idle_timeout: float, now: float) -> Heartbeat:
        return cls(
            ping_interval=ping_interval,
            idle_timeout=idle_timeout,
            last_activity=now,
            last_ping=now,
        )

    def touch(self, now: float) -> None:
        """Any frame from the client proves it is alive. Inbound frames only: our own ping does not
        reset the idle clock, otherwise a client that vanished would look alive forever."""
        self.last_activity = now

    def ping_due(self, now: float) -> bool:
        return now - self.last_ping >= self.ping_interval

    def mark_pinged(self, now: float) -> None:
        self.last_ping = now

    def idle(self, now: float) -> bool:
        return now - self.last_activity >= self.idle_timeout


__all__ = [
    "CLOSE_GOING_AWAY",
    "CLOSE_POLICY_VIOLATION",
    "CLOSE_TRY_AGAIN_LATER",
    "Heartbeat",
]

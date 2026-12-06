"""The connection and subscription registry — the process-local half of the realtime gateway.

Holding a socket grants nothing, so the registry does not decide access: each subscribe is
authorized by `realtime.authorization` and only then registered here. What the registry owns is
everything that has to be **bounded and re-checkable**:

* per-user, per-tenant and per-process connection caps;
* which run each connection may receive, so a fan-out message cannot be delivered to a connection
  that did not subscribe to that run;
* the ACL-version stamp a connection was authorized under. When the tenant's version moves, the
  subscriptions made under the old version are dropped and the connection is told to reconnect —
  a socket opened before a revocation must not keep receiving after it;
* a bounded send queue per connection, and the slow-consumer decision that follows a full one.

`publish` accepts the Redis channel name and payload unchanged, so the same routing runs whether
the producer is the local `emit` call or the Redis subscriber. The payload is re-validated as an
`AguiEvent` and its `run_id` must match the channel: Redis is a transport, and a transport is not
allowed to put a frame on a run it does not name.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Final

from ..core.logging import StructuredLogger
from ..errors import QuotaExceeded
from .backpressure import DEFAULT_SEND_QUEUE_LIMIT, SendQueue
from .events import AguiEvent
from .heartbeat import (
    CLOSE_GOING_AWAY,
    CLOSE_POLICY_VIOLATION,
    CLOSE_TRY_AGAIN_LATER,
    Heartbeat,
)

_log = StructuredLogger()

# How a connection ended. A code and a short, catalogue-like reason; never a sentence a frame or
# document could have supplied.
CLOSE_IDLE = "idle_timeout"
CLOSE_SLOW_CONSUMER = "slow_consumer"
CLOSE_ACL_CHANGED = "acl_changed"
CLOSE_CLIENT = "client_closed"

_CHANNEL_PREFIX: Final = "rt:"


@dataclass(frozen=True, slots=True)
class ConnectionLimits:
    per_user: int
    per_tenant: int
    per_process: int

    def __post_init__(self) -> None:
        for name, value in (
            ("per_user", self.per_user),
            ("per_tenant", self.per_tenant),
            ("per_process", self.per_process),
        ):
            if value < 1:
                raise ValueError(f"realtime connection limit {name} must be at least 1")


@dataclass(slots=True)
class Connection:
    connection_id: str
    tenant_id: str
    user_id: str
    acl_version: str
    queue: SendQueue
    heartbeat: Heartbeat
    runs: set[str] = field(default_factory=set)
    # Replay rows that did not fit in the bounded queue. Bounded by `service.MAX_RESUME_EVENTS`
    # at the call site; the send loop moves them into the queue as it drains. A client further
    # behind than that reloads instead of pinning the process.
    pending: deque[dict[str, object]] = field(default_factory=deque)
    close_reason: str | None = None
    close_code: int = 1000


class RealtimeHub:
    """One process's connections. Single-threaded by design: every method runs on the app loop."""

    __slots__ = (
        "_by_tenant",
        "_by_user",
        "_connections",
        "_idle_timeout",
        "_limits",
        "_ping_interval",
        "_send_queue_limit",
    )

    def __init__(
        self,
        *,
        limits: ConnectionLimits,
        ping_interval: float,
        idle_timeout: float,
        send_queue_limit: int = DEFAULT_SEND_QUEUE_LIMIT,
    ) -> None:
        if idle_timeout <= ping_interval:
            # An idle timeout shorter than the ping would close a healthy connection between two
            # pings. Refuse the configuration instead of discovering it under load.
            raise ValueError("idle timeout must be greater than the ping interval")
        self._limits = limits
        self._ping_interval = ping_interval
        self._idle_timeout = idle_timeout
        self._send_queue_limit = send_queue_limit
        self._connections: dict[str, Connection] = {}
        self._by_user: dict[tuple[str, str], set[str]] = {}
        self._by_tenant: dict[str, set[str]] = {}

    # --- lifecycle ---------------------------------------------------------------------------

    def open(
        self,
        *,
        connection_id: str,
        tenant_id: str,
        user_id: str,
        acl_version: str,
        now: float | None = None,
    ) -> Connection:
        """Register a connection or refuse it. A refused upgrade gets 1013, not a silent hang."""
        self._check_caps(tenant_id=tenant_id, user_id=user_id)
        started = time.monotonic() if now is None else now
        connection = Connection(
            connection_id=connection_id,
            tenant_id=tenant_id,
            user_id=user_id,
            acl_version=acl_version,
            queue=SendQueue(self._send_queue_limit),
            heartbeat=Heartbeat.start(
                ping_interval=self._ping_interval, idle_timeout=self._idle_timeout, now=started
            ),
        )
        self._connections[connection_id] = connection
        self._by_user.setdefault((tenant_id, user_id), set()).add(connection_id)
        self._by_tenant.setdefault(tenant_id, set()).add(connection_id)
        _log.info(
            "realtime.connection.opened",
            tenant_id=tenant_id,
            acl_version=acl_version,
            connection_count=len(self._connections),
        )
        return connection

    def close(self, connection: Connection, *, reason: str | None = None) -> None:
        """Release every counter for a connection. Idempotent: the receive and send loops both call
        it, and whichever runs second must not corrupt the counts."""
        current = self._connections.pop(connection.connection_id, None)
        if current is None:
            return
        if reason is not None and current.close_reason is None:
            current.close_reason = reason
        current.queue.close()
        user_key = (current.tenant_id, current.user_id)
        holders = self._by_user.get(user_key)
        if holders is not None:
            holders.discard(current.connection_id)
            if not holders:
                del self._by_user[user_key]
        tenants = self._by_tenant.get(current.tenant_id)
        if tenants is not None:
            tenants.discard(current.connection_id)
            if not tenants:
                del self._by_tenant[current.tenant_id]
        _log.info(
            "realtime.connection.closed",
            tenant_id=current.tenant_id,
            reason_code=current.close_reason or CLOSE_CLIENT,
            connection_count=len(self._connections),
        )

    def get(self, connection_id: str) -> Connection | None:
        return self._connections.get(connection_id)

    # --- subscriptions -----------------------------------------------------------------------

    def subscribe(self, connection: Connection, run_id: str) -> None:
        connection.runs.add(run_id)

    def unsubscribe(self, connection: Connection, run_id: str) -> None:
        connection.runs.discard(run_id)

    def pump(self, connection: Connection) -> None:
        """Move replay rows into the bounded queue while it has room.

        Called by the send loop after every frame and by the subscribe path after replay. Bounded
        on both sides: `pending` is capped at `service.MAX_RESUME_EVENTS` where it is filled, and
        the queue is capped here, so a client that is far behind cannot pin the process.
        """
        while connection.pending and connection.queue.depth < connection.queue.capacity:
            if not connection.queue.offer(connection.pending.popleft()):
                self._mark_slow(connection)
                return

    def slow_consumer(self, connection: Connection) -> None:
        """Public so the send loop can make the same slow-consumer decision the fan-out does."""
        self._mark_slow(connection)

    async def acl_changed(self, tenant_id: str, version: str) -> int:
        """Drop every subscription authorized under a stale version and ask the client to reconnect.

        Returning the count makes this observable: `0` means there was nothing to revoke, which is
        the difference between "no sockets" and "the notifier is not wired".
        """
        revoked = 0
        for connection_id in tuple(self._by_tenant.get(tenant_id, ())):
            connection = self._connections.get(connection_id)
            if connection is None or connection.acl_version == version:
                continue
            connection.runs.clear()
            connection.close_reason = CLOSE_ACL_CHANGED
            connection.close_code = CLOSE_POLICY_VIOLATION
            connection.queue.close()
            revoked += 1
        if revoked:
            _log.security(
                "realtime.subscriptions.revoked",
                tenant_id=tenant_id,
                acl_version=version,
                dropped_count=revoked,
            )
        return revoked

    # --- delivery ----------------------------------------------------------------------------

    def publish(self, channel: str, payload: str) -> int:
        """Deliver one published frame to the connections subscribed to its run.

        Returns the number of queues that accepted it. A full queue is not retried: it is a slow
        consumer, and the connection is marked for a resumable close so the API stops holding the
        backlog on that client's behalf.
        """
        tenant_id, run_id = _split_channel(channel)
        if tenant_id is None or run_id is None:
            _log.warn("realtime.fanout.rejected", reason_code="bad_channel")
            return 0

        try:
            event = AguiEvent.model_validate_json(payload)
        except ValueError:
            # A transport that carries anything but an envelope is not a transport for this stream.
            _log.warn("realtime.fanout.rejected", reason_code="invalid_event")
            return 0
        if event.run_id != run_id:
            _log.warn("realtime.fanout.rejected", reason_code="run_mismatch")
            return 0

        frame = event.model_dump(mode="json", exclude_none=True)
        delivered = 0
        for connection_id in tuple(self._by_tenant.get(tenant_id, ())):
            connection = self._connections.get(connection_id)
            if connection is None or run_id not in connection.runs:
                continue
            if not connection.queue.offer(frame):
                self._mark_slow(connection)
                continue
            delivered += 1
        return delivered

    # --- liveness ----------------------------------------------------------------------------

    def mark_idle(self, connection: Connection, now: float) -> bool:
        """Close one connection whose peer has not sent a frame within the idle timeout.

        Per connection rather than a sweep: the send loop calls this on its own socket, so the
        cost of liveness does not grow with the number of connections in the process.
        """
        if connection.close_reason is not None:
            return False
        if not connection.heartbeat.idle(now):
            return False
        connection.close_reason = CLOSE_IDLE
        connection.close_code = CLOSE_GOING_AWAY
        # Wake the sender so it observes the reason and closes the socket; an idle peer is not
        # going to read the frames still queued for it.
        connection.queue.close()
        return True

    def idle_connections(self, now: float) -> tuple[Connection, ...]:
        """Connections whose peer has not sent a frame within the idle timeout.

        Kept for the process-wide sweep a future metrics endpoint or an operator drain will need;
        the hot path uses `mark_idle`, which does not walk every connection.
        """
        return tuple(
            connection
            for connection in self._connections.values()
            if self.mark_idle(connection, now)
        )

    def connections(self) -> tuple[Connection, ...]:
        return tuple(self._connections.values())

    def connection_count(self) -> int:
        return len(self._connections)

    # --- internals ---------------------------------------------------------------------------

    def _check_caps(self, *, tenant_id: str, user_id: str) -> None:
        count = len(self._connections)
        if count >= self._limits.per_process:
            self._refuse("process", self._limits.per_process)
        if len(self._by_tenant.get(tenant_id, ())) >= self._limits.per_tenant:
            self._refuse("tenant", self._limits.per_tenant)
        if len(self._by_user.get((tenant_id, user_id), ())) >= self._limits.per_user:
            self._refuse("user", self._limits.per_user)

    @staticmethod
    def _refuse(scope: str, limit: int) -> None:
        # `quota_exceeded` is the contract's code for "a bounded resource is full"; the scope is a
        # detail, not a second code the generated clients would not know.
        raise QuotaExceeded(
            "too many realtime connections",
            reason_code="connection_limit",
            scope=scope,
            limit=limit,
        )

    def _mark_slow(self, connection: Connection) -> None:
        if connection.close_reason is None:
            connection.close_reason = CLOSE_SLOW_CONSUMER
            connection.close_code = CLOSE_TRY_AGAIN_LATER
            connection.queue.close()
            _log.security(
                "realtime.slow_consumer",
                tenant_id=connection.tenant_id,
                dropped_count=connection.queue.dropped,
            )


def _split_channel(channel: str) -> tuple[str | None, str | None]:
    if not channel.startswith(_CHANNEL_PREFIX):
        return None, None
    tenant_id, _, run_id = channel[len(_CHANNEL_PREFIX) :].partition(":")
    if not tenant_id or not run_id or ":" in run_id:
        return None, None
    return tenant_id, run_id


__all__ = [
    "CLOSE_ACL_CHANGED",
    "CLOSE_CLIENT",
    "CLOSE_IDLE",
    "CLOSE_SLOW_CONSUMER",
    "Connection",
    "ConnectionLimits",
    "RealtimeHub",
]

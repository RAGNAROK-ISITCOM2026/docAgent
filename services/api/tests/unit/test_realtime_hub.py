"""Unit tests for the realtime hub: caps, routing, heartbeat, idle and ACL revocation.

These are the process-local rules that a transport test cannot reach cheaply. The transport suite
still proves the socket loop; this one proves the decisions it delegates, including the ones that
must fail closed (a frame for another run, a stale-version subscription, a full queue).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from docagent_shared import Role
from factories import make_context

from app.errors import QuotaExceeded
from app.policy.acl_versions import AclVersionRegistry
from app.realtime.backpressure import SendQueue
from app.realtime.events import AguiEvent, EventType, fanout_channel
from app.realtime.heartbeat import (
    CLOSE_GOING_AWAY,
    CLOSE_TRY_AGAIN_LATER,
    Heartbeat,
)
from app.realtime.subscriptions import (
    CLOSE_ACL_CHANGED,
    CLOSE_IDLE,
    CLOSE_SLOW_CONSUMER,
    ConnectionLimits,
    RealtimeHub,
)
from app.realtime.ws_router import _heartbeat_loop, _send_loop

TENANT = "tenant-a"
RUN_ID = "run-rt-1"
OTHER_RUN = "run-rt-2"


def make_hub(*, per_user: int = 4, per_tenant: int = 8, per_process: int = 16) -> RealtimeHub:
    return RealtimeHub(
        limits=ConnectionLimits(per_user=per_user, per_tenant=per_tenant, per_process=per_process),
        ping_interval=20.0,
        idle_timeout=120.0,
    )


def make_event(run_id: str = RUN_ID, sequence: int = 1) -> AguiEvent:
    return AguiEvent(
        event=EventType.STEP_FINISHED,
        run_id=run_id,
        correlation_id="cid-0123456789abcdef",
        sequence=sequence,
        emitted_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        step_id="analyse",
    )


def open_connection(hub: RealtimeHub, *, user: str = "user-1", tenant: str = TENANT) -> object:
    connection = hub.open(
        connection_id=f"conn-{user}-{hub.connection_count()}",
        tenant_id=tenant,
        user_id=user,
        acl_version="7",
    )
    return connection


# --- bounded send queue ---------------------------------------------------------------------


def test_a_send_queue_refuses_a_zero_limit() -> None:
    with pytest.raises(ValueError):
        SendQueue(0)


def test_a_full_queue_records_the_drop_and_refuses_the_frame() -> None:
    queue = SendQueue(1)
    assert queue.offer({"sequence": 1})
    assert not queue.offer({"sequence": 2})
    assert queue.dropped == 1
    assert queue.depth == 1


def test_a_closed_queue_accepts_nothing_more_and_wakes_its_consumer() -> None:
    async def scenario() -> dict[str, object] | None:
        queue = SendQueue(2)
        assert queue.offer({"sequence": 1})
        queue.close()
        assert not queue.offer({"sequence": 2})
        # The frame already queued is still handed over, then the consumer is released with None.
        first = await queue.get()
        assert first == {"sequence": 1}
        return await queue.get()

    assert asyncio.run(scenario()) is None


# --- heartbeat ------------------------------------------------------------------------------


def test_ping_and_idle_are_measured_on_the_monotonic_clock() -> None:
    beat = Heartbeat.start(ping_interval=20.0, idle_timeout=120.0, now=100.0)
    assert not beat.ping_due(119.9)
    assert beat.ping_due(120.0)
    beat.mark_pinged(120.0)
    assert not beat.ping_due(130.0)
    assert not beat.idle(219.9)
    assert beat.idle(220.0)


def test_an_inbound_frame_resets_idle_but_not_the_ping_clock() -> None:
    beat = Heartbeat.start(ping_interval=20.0, idle_timeout=120.0, now=0.0)
    beat.touch(60.0)
    assert not beat.idle(179.9)
    assert beat.ping_due(20.0)


def test_a_zero_interval_is_refused() -> None:
    with pytest.raises(ValueError):
        Heartbeat.start(ping_interval=0, idle_timeout=120.0, now=0.0)
    with pytest.raises(ValueError):
        Heartbeat.start(ping_interval=20.0, idle_timeout=0, now=0.0)


# --- caps -----------------------------------------------------------------------------------


def test_the_connection_caps_are_per_user_tenant_and_process() -> None:
    hub = make_hub(per_user=1, per_tenant=2, per_process=3)

    open_connection(hub, user="user-1")
    with pytest.raises(QuotaExceeded) as user_limit:
        open_connection(hub, user="user-1")
    assert user_limit.value.details["scope"] == "user"
    assert user_limit.value.details["limit"] == 1

    open_connection(hub, user="user-2")
    with pytest.raises(QuotaExceeded) as tenant_limit:
        open_connection(hub, user="user-3")
    assert tenant_limit.value.details["scope"] == "tenant"

    open_connection(hub, user="user-3", tenant="tenant-b")
    with pytest.raises(QuotaExceeded) as process_limit:
        open_connection(hub, user="user-4", tenant="tenant-b")
    assert process_limit.value.details["scope"] == "process"


def test_closing_a_connection_releases_its_counters() -> None:
    hub = make_hub(per_user=1)
    first = open_connection(hub, user="user-1")
    hub.close(first)  # type: ignore[arg-type]
    second = open_connection(hub, user="user-1")
    assert hub.connection_count() == 1
    assert second is not None


def test_close_is_idempotent_so_both_loops_may_call_it() -> None:
    hub = make_hub()
    connection = open_connection(hub)
    hub.close(connection)  # type: ignore[arg-type]
    hub.close(connection)  # type: ignore[arg-type]
    assert hub.connection_count() == 0


# --- routing --------------------------------------------------------------------------------


def test_a_published_event_reaches_only_a_subscribed_connection() -> None:
    hub = make_hub()
    subscribed = open_connection(hub, user="user-1")
    subscriber = open_connection(hub, user="user-2")
    hub.subscribe(subscribed, RUN_ID)  # type: ignore[arg-type]

    delivered = hub.publish(fanout_channel(TENANT, RUN_ID), make_event().model_dump_json())

    assert delivered == 1
    assert not subscriber.queue.closed  # type: ignore[attr-defined]


def test_an_event_for_another_run_is_refused_by_the_channel_check() -> None:
    hub = make_hub()
    connection = open_connection(hub)
    hub.subscribe(connection, RUN_ID)  # type: ignore[arg-type]

    delivered = hub.publish(fanout_channel(TENANT, OTHER_RUN), make_event().model_dump_json())

    assert delivered == 0


def test_a_payload_whose_envelope_names_another_run_is_refused() -> None:
    hub = make_hub()
    connection = open_connection(hub)
    hub.subscribe(connection, RUN_ID)  # type: ignore[arg-type]

    delivered = hub.publish(
        fanout_channel(TENANT, RUN_ID), make_event(run_id=OTHER_RUN).model_dump_json()
    )

    assert delivered == 0


def test_a_payload_that_is_not_an_envelope_is_refused() -> None:
    """Redis is a transport: it may not put arbitrary text on the stream."""
    hub = make_hub()
    connection = open_connection(hub)
    hub.subscribe(connection, RUN_ID)  # type: ignore[arg-type]

    assert hub.publish(fanout_channel(TENANT, RUN_ID), '{"canary": "document text"}') == 0
    assert hub.publish("not-a-channel", make_event().model_dump_json()) == 0


def test_a_full_connection_queue_is_a_slow_consumer_with_a_resumable_code() -> None:
    hub = RealtimeHub(
        limits=ConnectionLimits(per_user=4, per_tenant=8, per_process=16),
        ping_interval=20.0,
        idle_timeout=120.0,
        send_queue_limit=1,
    )
    connection = open_connection(hub)
    hub.subscribe(connection, RUN_ID)  # type: ignore[arg-type]

    first = hub.publish(fanout_channel(TENANT, RUN_ID), make_event(sequence=1).model_dump_json())
    second = hub.publish(fanout_channel(TENANT, RUN_ID), make_event(sequence=2).model_dump_json())

    assert first == 1
    assert second == 0
    assert connection.close_reason == CLOSE_SLOW_CONSUMER  # type: ignore[attr-defined]
    assert connection.close_code == CLOSE_TRY_AGAIN_LATER  # type: ignore[attr-defined]


# --- liveness and ACL rotation ---------------------------------------------------------------


def test_an_idle_connection_is_marked_going_away() -> None:
    hub = make_hub()
    connection = open_connection(hub)
    connection.heartbeat.last_activity = 0.0  # type: ignore[attr-defined]

    idle = hub.idle_connections(now=10_000.0)

    assert connection in idle
    assert connection.close_reason == "idle_timeout"  # type: ignore[attr-defined]
    assert connection.close_code == CLOSE_GOING_AWAY  # type: ignore[attr-defined]
    # The idle close wakes the send loop rather than waiting for the next frame.
    assert connection.queue.closed  # type: ignore[attr-defined]


def test_pump_moves_bounded_replay_into_the_queue() -> None:
    hub = RealtimeHub(
        limits=ConnectionLimits(per_user=4, per_tenant=8, per_process=16),
        ping_interval=20.0,
        idle_timeout=120.0,
        send_queue_limit=2,
    )
    connection = open_connection(hub)
    connection.pending.extend({"sequence": sequence} for sequence in range(5))  # type: ignore[attr-defined]

    hub.pump(connection)  # type: ignore[arg-type]

    assert connection.queue.depth == 2  # type: ignore[attr-defined]
    assert len(connection.pending) == 3  # type: ignore[attr-defined]
    assert connection.close_reason is None  # type: ignore[attr-defined]


def test_an_acl_bump_revokes_only_connections_on_the_old_version() -> None:
    hub = make_hub()
    stale = open_connection(hub, user="user-1")
    fresh = hub.open(
        connection_id="conn-fresh", tenant_id=TENANT, user_id="user-2", acl_version="8"
    )
    hub.subscribe(stale, RUN_ID)  # type: ignore[arg-type]
    hub.subscribe(fresh, RUN_ID)

    revoked = asyncio.run(hub.acl_changed(TENANT, "8"))

    assert revoked == 1
    assert stale.close_reason == CLOSE_ACL_CHANGED  # type: ignore[attr-defined]
    assert stale.runs == set()  # type: ignore[attr-defined]
    assert fresh.close_reason is None


def test_the_acl_registry_notifies_a_wired_hub() -> None:
    class Store:
        def __init__(self) -> None:
            self.version = "0"

        async def current(self, tenant_id: str) -> str | None:
            return self.version

        async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
            self.version = candidate
            return candidate

    hub = make_hub()
    stale = open_connection(hub)
    hub.subscribe(stale, RUN_ID)  # type: ignore[arg-type]
    registry = AclVersionRegistry(Store(), notifier=hub)

    context = make_context(roles={Role.TENANT_ADMIN}, acl_version="0")
    assert asyncio.run(registry.bump(context, reason_code="test")) == "1"
    assert stale.close_reason == CLOSE_ACL_CHANGED  # type: ignore[attr-defined]


# --- configuration refusals and small accessors ---------------------------------------------


def test_connection_limits_and_heartbeat_ordering_are_refused_at_construction() -> None:
    with pytest.raises(ValueError):
        ConnectionLimits(per_user=0, per_tenant=8, per_process=16)
    with pytest.raises(ValueError):
        # An idle timeout at or below the ping interval would close a healthy connection.
        RealtimeHub(
            limits=ConnectionLimits(per_user=1, per_tenant=1, per_process=1),
            ping_interval=20.0,
            idle_timeout=20.0,
        )


def test_close_records_the_reason_and_lookup_survives_until_then() -> None:
    hub = make_hub()
    connection = open_connection(hub)
    assert hub.get(connection.connection_id) is connection
    hub.close(connection, reason="operator_drain")
    assert connection.close_reason == "operator_drain"
    assert hub.get(connection.connection_id) is None
    assert hub.connections() == ()


def test_unsubscribe_and_slow_consumer_are_idempotent() -> None:
    hub = make_hub()
    connection = open_connection(hub)
    hub.subscribe(connection, RUN_ID)
    hub.unsubscribe(connection, RUN_ID)
    assert connection.runs == set()  # type: ignore[attr-defined]

    hub.slow_consumer(connection)
    hub.slow_consumer(connection)  # a second call must not overwrite the first reason
    assert connection.close_reason == CLOSE_SLOW_CONSUMER  # type: ignore[attr-defined]


def test_mark_idle_is_idempotent_and_leaves_a_live_connection_open() -> None:
    hub = make_hub()
    connection = open_connection(hub)
    assert not hub.mark_idle(connection, now=1.0)
    assert connection.close_reason is None  # type: ignore[attr-defined]

    connection.heartbeat.last_activity = 0.0  # type: ignore[attr-defined]
    assert hub.mark_idle(connection, now=10_000.0)
    assert connection.close_reason == CLOSE_IDLE  # type: ignore[attr-defined]
    # The second call sees a reason already set and does nothing.
    assert not hub.mark_idle(connection, now=20_000.0)


def test_a_publish_on_a_malformed_channel_is_refused_without_delivering() -> None:
    hub = make_hub()
    connection = open_connection(hub)
    hub.subscribe(connection, RUN_ID)

    assert hub.publish(f"rt:{TENANT}:", make_event().model_dump_json()) == 0
    assert hub.publish(f"rt:{TENANT}:{RUN_ID}:extra", make_event().model_dump_json()) == 0


# --- the socket loops, against a fake socket -------------------------------------------------


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []
        self.closed: tuple[int, str] | None = None

    async def send_json(self, frame: dict[str, object]) -> None:
        self.sent.append(frame)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = (code, reason)


def test_the_send_loop_drops_a_duplicate_sequence_and_closes_on_a_closed_queue() -> None:
    async def scenario() -> list[dict[str, object]]:
        hub = make_hub()
        connection = hub.open(
            connection_id="conn-1", tenant_id=TENANT, user_id="user-1", acl_version="7"
        )
        socket = FakeSocket()
        task = asyncio.create_task(_send_loop(socket, connection, hub=hub))  # type: ignore[arg-type]
        connection.queue.offer({"run_id": RUN_ID, "sequence": 1})
        connection.queue.offer({"run_id": RUN_ID, "sequence": 1})
        connection.queue.offer({"run_id": RUN_ID, "sequence": 2})
        await asyncio.sleep(0.01)
        connection.queue.close()
        await asyncio.wait_for(task, timeout=1.0)
        assert socket.closed is not None
        return socket.sent

    sent = asyncio.run(scenario())
    assert [frame["sequence"] for frame in sent] == [1, 2]


def test_the_heartbeat_loop_pings_and_then_closes_an_idle_peer() -> None:
    async def scenario() -> RealtimeHub:
        hub = RealtimeHub(
            limits=ConnectionLimits(per_user=4, per_tenant=8, per_process=16),
            ping_interval=0.02,
            idle_timeout=0.2,
        )
        connection = hub.open(
            connection_id="conn-1", tenant_id=TENANT, user_id="user-1", acl_version="7"
        )
        task = asyncio.create_task(_heartbeat_loop(connection, hub=hub))
        await asyncio.sleep(0.06)
        # A ping was queued, not sent by this loop; the send loop owns the socket.
        pings = [frame for frame in connection.queue._items if frame.get("type") == "ping"]
        assert pings, "the heartbeat loop must ping on its interval"
        await asyncio.sleep(0.2)
        await asyncio.wait_for(task, timeout=1.0)
        return hub

    hub = asyncio.run(scenario())
    connection = hub.connections()[0]
    assert connection.close_reason == CLOSE_IDLE
    assert connection.close_code == CLOSE_GOING_AWAY

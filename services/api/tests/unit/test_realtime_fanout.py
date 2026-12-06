"""The Redis subscriber: transport only, best effort, and it must always release its socket.

`fanout.py` is the read side of the pub/sub channel. Its two properties are the ones that matter
when Redis misbehaves: a message from the transport is handed to the hub (which re-validates it),
and a failed subscription is retried without ever taking the API down. Redis is faked here
because the behaviour under test is the loop, not the client library.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.realtime.events import AguiEvent, EventType, fanout_channel
from app.realtime.fanout import RedisFanoutSubscriber
from app.realtime.subscriptions import ConnectionLimits, RealtimeHub

TENANT = "tenant-a"
RUN_ID = "run-rt-1"


def make_hub() -> RealtimeHub:
    return RealtimeHub(
        limits=ConnectionLimits(per_user=4, per_tenant=8, per_process=16),
        ping_interval=20.0,
        idle_timeout=120.0,
    )


def make_event(sequence: int = 1) -> AguiEvent:
    return AguiEvent(
        event=EventType.STEP_FINISHED,
        run_id=RUN_ID,
        correlation_id="cid-0123456789abcdef",
        sequence=sequence,
        emitted_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        step_id="analyse",
    )


class FakePubSub:
    """An async message stream that blocks after its scripted messages, like a real channel."""

    def __init__(self, messages: list[dict[str, object]] | None = None, *, fail: bool = False):
        self.messages = messages or []
        self.fail = fail
        self.subscribed: list[str] = []
        self.unsubscribed: list[str] = []
        self.closed = False
        self._gate = asyncio.Event()

    async def psubscribe(self, pattern: str) -> None:
        if self.fail:
            raise RuntimeError("redis is down")
        self.subscribed.append(pattern)

    async def listen(self):  # type: ignore[no-untyped-def]
        for message in self.messages:
            yield message
        # A real `listen()` blocks between messages. Holding here keeps the task alive so the test
        # asserts delivery before it cancels the loop.
        await self._gate.wait()

    async def punsubscribe(self, pattern: str) -> None:
        self.unsubscribed.append(pattern)

    async def aclose(self) -> None:
        self.closed = True


def install_fake_redis(monkeypatch: pytest.MonkeyPatch, pubsub: FakePubSub) -> None:
    # The real client library is installed; only its connection factory is replaced, so the
    # `import redis.asyncio` in the subscriber behaves exactly as it does in production.
    import redis.asyncio as redis_asyncio

    monkeypatch.setattr(
        redis_asyncio,
        "from_url",
        lambda url, decode_responses=False: SimpleNamespace(pubsub=lambda: pubsub),
    )


def test_the_subscriber_routes_a_published_frame_into_the_hub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pubsub = FakePubSub(
        [
            # A control message the loop must ignore.
            {"type": "psubscribe", "channel": "rt:*", "data": 1},
            {
                "type": "pmessage",
                "channel": fanout_channel(TENANT, RUN_ID),
                "data": make_event().model_dump_json(),
            },
        ]
    )
    install_fake_redis(monkeypatch, pubsub)

    async def scenario() -> dict[str, object] | None:
        hub = make_hub()
        connection = hub.open(
            connection_id="conn-1", tenant_id=TENANT, user_id="user-1", acl_version="7"
        )
        hub.subscribe(connection, RUN_ID)
        subscriber = RedisFanoutSubscriber("redis://unused", hub, retry_seconds=3600)
        await subscriber.start()

        for _ in range(200):
            if connection.queue.depth:
                break
            await asyncio.sleep(0)
        await subscriber.close()
        assert pubsub.subscribed == ["rt:*"]
        assert pubsub.unsubscribed == ["rt:*"]
        assert pubsub.closed
        return await connection.queue.get()

    frame = asyncio.run(scenario())
    assert frame is not None
    assert frame["run_id"] == RUN_ID
    assert frame["sequence"] == 1


def test_a_subscription_failure_is_retried_and_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pubsub = FakePubSub(fail=True)
    install_fake_redis(monkeypatch, pubsub)

    async def scenario() -> None:
        subscriber = RedisFanoutSubscriber("redis://unused", make_hub(), retry_seconds=3600)
        await subscriber.start()
        await asyncio.sleep(0.05)
        await subscriber.close()
        assert pubsub.closed

    asyncio.run(scenario())


def test_closing_a_subscriber_that_never_started_is_harmless() -> None:
    asyncio.run(RedisFanoutSubscriber("redis://unused", make_hub()).close())

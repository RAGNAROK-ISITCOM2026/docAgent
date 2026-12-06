"""`WS /api/v1/ws` and the SSE fallback `GET /api/v1/runs/{run_id}/events`.

The handshake is authorized from the context the middleware built; an upgrade whose identity did
not come from the trusted proxy never reaches this file. Subscription is authorized per run and
re-authorized on every subscribe — holding the socket grants nothing. Events carry identifiers and
progress only, which `AguiEvent` enforces by forbidding every other field.

The socket is a small three-task machine:

* a **receive** loop that validates and dispatches inbound frames;
* a **send** loop that is the only writer to the socket, draining the connection's bounded queue;
* a **heartbeat** loop that pings on `REALTIME_PING_INTERVAL` and closes an idle peer with a code
  the client can distinguish from a network failure.

Every outbound frame — replay, ack, refusal, ping — goes through the one queue, so a slow client
cannot make one path grow memory while another is bounded. The shared `RealtimeHub` owns routing,
the connection caps, the bounded queue and the slow-consumer decision; this file owns the socket.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any

from docagent_shared import DocAgentError, RequestContext
from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from ..core.deps import ContextDep
from ..core.logging import StructuredLogger
from ..errors import InternalError, NotFound, ValidationFailed, is_retryable
from . import service
from .authorization import RunAccess, authorize_subscribe
from .commands import Executor, dispatch, parse_command
from .events import AguiEvent
from .execution import build_executor
from .heartbeat import CLOSE_TRY_AGAIN_LATER
from .subscriptions import Connection, RealtimeHub

router = APIRouter(tags=["runs"])
_log = StructuredLogger()

# A slow consumer is disconnected rather than allowed to grow API memory.
SEND_QUEUE_LIMIT = 100
POLL_INTERVAL_SECONDS = 1.0
# An SSE connection is recycled rather than held forever: the client resumes from `last_sequence`,
# so a bounded lifetime costs nothing and keeps a forgotten tab from pinning a worker.
STREAM_MAX_SECONDS = 900.0
MAX_SAFE_SEQUENCE = 9_007_199_254_740_991

PING_FRAME = {"type": "ping"}
PONG_FRAME = {"type": "pong"}
# The envelope's own `Identifier` constraint: an opaque prefixed id, no dot and no colon. Compiled
# here because validating a control frame should not require constructing an event.
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _state(app: Any, name: str) -> Any:
    adapter = getattr(app.state, name, None)
    if adapter is None:
        raise InternalError("adapter is not wired", reason_code="missing_adapter", field=name)
    return adapter


async def _run_access(app: Any, context: Any, run_id: str) -> RunAccess:
    """The run's ACL facts come from the repository; an unreadable run is reported as not found."""
    access = await _state(app, "run_access_provider")(context, run_id)
    if not isinstance(access, RunAccess):
        raise NotFound("run not found", run_id=run_id)
    return access


def _event_of(row: Mapping[str, Any]) -> AguiEvent:
    """One journal row -> the one envelope both transports send.

    `tenant_id` is dropped before validation rather than after: the row is tenant-scoped because
    the journal is, and the browser already knows which tenant it is in, so echoing it back would
    put an identifier on the wire the frame has no use for. `AguiEvent` then forbids every other
    field, which is what makes "the stream carries identifiers and progress only" a property of
    *both* transports instead of whichever one was written first.
    """
    return AguiEvent.model_validate({k: v for k, v in row.items() if k != "tenant_id"})


def _frame_of(event: AguiEvent) -> dict[str, object]:
    return event.model_dump(mode="json", exclude_none=True)


@router.get("/runs/{run_id}/events", summary="AG-UI event stream (SSE)")
async def stream_events(
    request: Request,
    context: ContextDep,
    run_id: str,
    last_sequence: int = Query(default=0, ge=0, le=MAX_SAFE_SEQUENCE),
) -> StreamingResponse:
    journal = _state(request.app, "event_journal")
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)

    async def generator() -> AsyncIterator[str]:
        sequence = last_sequence
        started = time.monotonic()
        while not await request.is_disconnected():
            if time.monotonic() - started > STREAM_MAX_SECONDS:
                # Bounded lifetime, not an error: the client reconnects with `last_sequence` and
                # loses nothing, and a forgotten tab stops holding a worker on an 8 GB host.
                yield ": reconnect\n\n"
                return
            rows = await service.resume(context, access, last_sequence=sequence, journal=journal)
            for row in rows:
                event = _event_of(row)
                sequence = max(sequence, event.sequence)
                yield event.as_sse()
            if not rows:
                # A comment frame keeps the connection warm through proxies with an idle timeout
                # without inventing an event. It carries no data, by construction.
                yield ": keepalive\n\n"
                await asyncio.sleep(POLL_INTERVAL_SECONDS)

    return StreamingResponse(generator(), media_type="text/event-stream")


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    context: RequestContext | None = websocket.scope.get("request_context")
    if context is None:
        # The middleware refuses an untrusted upgrade before this point; this is belt and braces.
        await websocket.close(code=1008)
        return

    hub = getattr(websocket.app.state, "realtime_hub", None)
    if not isinstance(hub, RealtimeHub):
        # A missing hub is a wiring failure, not a client error. 1011 says so without inventing a
        # reason sentence; the server log carries `missing_adapter`.
        _log.error("realtime.hub.missing", reason_code="missing_adapter", field="realtime_hub")
        await websocket.close(code=1011)
        return

    await websocket.accept()
    try:
        connection = hub.open(
            connection_id=f"conn-{uuid.uuid4().hex}",
            tenant_id=str(context.tenant_id),
            user_id=context.user_id,
            acl_version=context.acl_version,
        )
    except DocAgentError as exc:
        # `quota_exceeded`/`connection_limit`: retryable, so 1013 tells the client to reconnect
        # rather than treat the refusal as a protocol error.
        _log.security(
            "realtime.connection.refused",
            tenant_id=str(context.tenant_id),
            reason_code=exc.code,
        )
        await websocket.close(code=CLOSE_TRY_AGAIN_LATER, reason="connection_limit")
        return

    journal = _state(websocket.app, "event_journal")
    store = _state(websocket.app, "idempotency_store")
    # Built once per socket, not per frame: the adapters do not change mid-connection, and the
    # executor is what makes `command_ack` mean that something actually happened.
    execute = build_executor(websocket.app)

    tasks = {
        asyncio.create_task(
            _receive_loop(
                websocket,
                context,
                connection,
                hub=hub,
                journal=journal,
                store=store,
                execute=execute,
            )
        ),
        asyncio.create_task(_send_loop(websocket, connection, hub=hub)),
        asyncio.create_task(_heartbeat_loop(connection, hub=hub)),
    }
    try:
        # Whichever loop ends first ends the connection: a client disconnect, a socket write error
        # or an idle/slow-consumer/ACL close all mean the other two have nothing left to do.
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task.cancelled():
                continue
            error = task.exception()
            if error is not None and not isinstance(error, WebSocketDisconnect):
                _log.warn("realtime.connection.failed", reason_code="connection_failed")
    finally:
        for task in tasks:
            task.cancel()
        # Retrieve every outcome: a cancelled task that nobody awaited is a warning from the event
        # loop *after* the socket is gone, which hides the real one.
        await asyncio.gather(*tasks, return_exceptions=True)
        hub.close(connection)
        _log.info("realtime.disconnected")


async def _receive_loop(
    websocket: WebSocket,
    context: RequestContext,
    connection: Connection,
    *,
    hub: RealtimeHub,
    journal: Any,
    store: Any,
    execute: Executor,
) -> None:
    while True:
        try:
            message = await websocket.receive_json()
        except WebSocketDisconnect:
            return
        except ValueError:
            # Not JSON. That is a malformed frame, not a reason to drop a working socket: refuse it
            # as a code and keep listening. No echo, ever.
            _enqueue(
                connection,
                hub,
                {"type": "command_rejected", "error_code": "validation_failed", "retryable": False},
            )
            continue
        # Any inbound frame proves the peer is alive. Only inbound: our own ping must not reset a
        # client's idle clock, or a vanished peer would look alive forever.
        connection.heartbeat.touch(time.monotonic())
        try:
            await _handle_frame(
                websocket,
                context,
                connection,
                message,
                hub=hub,
                journal=journal,
                store=store,
                execute=execute,
            )
        except DocAgentError as error:
            # One refused frame does not close the socket; the client is told which check refused
            # it, as a code. Never the frame back, never a reason sentence.
            _enqueue(
                connection,
                hub,
                {
                    "type": "command_rejected",
                    "error_code": error.code,
                    "retryable": is_retryable(error),
                },
            )


async def _handle_frame(
    websocket: WebSocket,
    context: RequestContext,
    connection: Connection,
    message: object,
    *,
    hub: RealtimeHub,
    journal: Any,
    store: Any,
    execute: Executor,
) -> None:
    if isinstance(message, dict) and message.get("type") == "pong":
        # The heartbeat already recorded the activity; a pong has no other effect.
        return

    if isinstance(message, dict) and message.get("type") == "ping":
        # Half-duplex clients send their own ping; answer so a `pong`-driven client keeps its clock
        # fed. The frame is a control frame, never a journal event.
        _enqueue(connection, hub, dict(PONG_FRAME))
        return

    if isinstance(message, dict) and message.get("type") == "unsubscribe":
        run_id = _run_id_of(message)
        hub.unsubscribe(connection, run_id)
        connection.pending = deque(
            frame for frame in connection.pending if frame.get("run_id") != run_id
        )
        return

    if isinstance(message, dict) and message.get("type") == "subscribe":
        run_id = _run_id_of(message)
        last_sequence = _last_sequence_of(message)
        access = await _run_access(websocket.app, context, run_id)
        # Register before replaying so an event emitted during the read is queued rather than
        # missed. The overlap is harmless: the send loop drops any sequence it already sent.
        hub.subscribe(connection, run_id)
        try:
            rows = await service.resume(
                context, access, last_sequence=last_sequence, journal=journal
            )
        except Exception:
            hub.unsubscribe(connection, run_id)
            raise
        for row in rows:
            if connection.close_reason is not None:
                return
            if len(connection.pending) >= service.MAX_RESUME_EVENTS:
                # The client is further behind than the bounded window: keep the newest frames and
                # let the client's own `last_sequence` reload fill any hole. Never grow unbounded.
                connection.pending.popleft()
            connection.pending.append(_frame_of(_event_of(row)))
        # Hand the queue as much of the replay as fits. `pump` wakes the send loop through the
        # queue's event, so a replay is delivered before the first heartbeat.
        hub.pump(connection)
        return

    # Everything else must be a contract-shaped command: pydantic-validated, authorized per run,
    # and executed exactly once per `idempotency_key`.
    command = parse_command(message)
    access = await _run_access(websocket.app, context, command.run_id)
    ack, _replayed = await dispatch(
        context, access, command, store=store, now=datetime.now(UTC), execute=execute
    )
    # A replay receives this same acknowledgement without the command running a second time.
    _enqueue(connection, hub, ack.model_dump(mode="json"))


def _run_id_of(message: Mapping[str, Any]) -> str:
    run_id = message.get("run_id")
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValidationFailed("run_id is malformed", field="run_id")
    return run_id


def _last_sequence_of(message: Mapping[str, Any]) -> int:
    value = message.get("last_sequence", 0)
    # `bool` is an `int` subclass; a `true` cursor is not a cursor.
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_SAFE_SEQUENCE:
        raise ValidationFailed("last_sequence is malformed", field="last_sequence")
    return value


def _enqueue(connection: Connection, hub: RealtimeHub, frame: dict[str, object]) -> None:
    if not connection.queue.offer(frame):
        hub.slow_consumer(connection)


async def _send_loop(websocket: WebSocket, connection: Connection, *, hub: RealtimeHub) -> None:
    """The only writer to the socket: drain the bounded queue and close when told to.

    Nothing here cancels a pending read, so no frame is ever lost to a timeout race. Liveness is
    the heartbeat task's job; this loop parks on the queue until there is a frame or the queue is
    closed, which is how every close path (idle, slow consumer, ACL change, server shutdown) wakes
    it.
    """
    sent: dict[str, int] = {}
    while True:
        if connection.close_reason is not None:
            await _close(websocket, connection)
            return
        # Replay rows that did not fit wait in `pending`; move them in as the queue drains.
        hub.pump(connection)

        frame = await connection.queue.get()
        if frame is None:
            await _close(websocket, connection)
            return

        sequence = frame.get("sequence")
        run_id = frame.get("run_id")
        if isinstance(sequence, int) and isinstance(run_id, str):
            previous = sent.get(run_id)
            if previous is not None and sequence <= previous:
                # The same event reached us twice (local publish and Redis) or a replay overlapped a
                # live frame. Sequence is monotonic per run, so a non-increasing value is a
                # duplicate, never new data.
                continue
            sent[run_id] = sequence

        try:
            await websocket.send_json(frame)
        except (WebSocketDisconnect, RuntimeError):
            return


async def _heartbeat_loop(connection: Connection, *, hub: RealtimeHub) -> None:
    """Ping on the configured interval and close an idle peer.

    Sleeping on `ping_interval` (not on a computed deadline) keeps the arithmetic out of the hot
    path: every wake either pings or closes, and the idle timeout is a whole number of pings larger
    than the interval — `RealtimeHub` refuses any other configuration at boot.
    """
    interval = connection.heartbeat.ping_interval
    while True:
        await asyncio.sleep(interval)
        now = time.monotonic()
        if hub.mark_idle(connection, now):
            return
        if connection.heartbeat.ping_due(now):
            connection.heartbeat.mark_pinged(now)
            _enqueue(connection, hub, dict(PING_FRAME))
            if connection.close_reason is not None:
                # The ping itself hit a full queue: the peer is not reading.
                return


async def _close(websocket: WebSocket, connection: Connection) -> None:
    try:
        await websocket.close(
            code=connection.close_code, reason=(connection.close_reason or "")[:120]
        )
    except (WebSocketDisconnect, RuntimeError):
        pass

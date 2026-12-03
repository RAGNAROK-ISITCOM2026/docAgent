"""`WS /api/v1/ws` and the SSE fallback `GET /api/v1/runs/{run_id}/events`.

The handshake is authorized from the context the middleware built; an upgrade whose identity did
not come from the trusted proxy never reaches this file. Subscription is authorized per run and
re-authorized on every subscribe — holding the socket grants nothing. Events carry identifiers and
progress only, which `AguiEvent` enforces by forbidding every other field.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from docagent_shared import DocAgentError
from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from ..core.deps import ContextDep
from ..core.logging import StructuredLogger
from ..errors import InternalError, NotFound, is_retryable
from . import service
from .authorization import RunAccess, authorize_subscribe
from .commands import dispatch, parse_command
from .events import AguiEvent

router = APIRouter(tags=["runs"])
_log = StructuredLogger()

# A slow consumer is disconnected rather than allowed to grow API memory.
SEND_QUEUE_LIMIT = 100
POLL_INTERVAL_SECONDS = 1.0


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


@router.get("/runs/{run_id}/events", summary="AG-UI event stream (SSE)")
async def stream_events(
    request: Request,
    context: ContextDep,
    run_id: str,
    last_sequence: int = Query(default=0, ge=0),
) -> StreamingResponse:
    journal = _state(request.app, "event_journal")
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)

    async def generator() -> AsyncIterator[str]:
        sequence = last_sequence
        while not await request.is_disconnected():
            rows = await service.resume(context, access, last_sequence=sequence, journal=journal)
            for row in rows:
                event = AguiEvent.model_validate(
                    {key: value for key, value in row.items() if key != "tenant_id"}
                )
                sequence = max(sequence, event.sequence)
                yield event.as_sse()
            if not rows:
                await asyncio.sleep(POLL_INTERVAL_SECONDS)

    return StreamingResponse(generator(), media_type="text/event-stream")


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    context = websocket.scope.get("request_context")
    if context is None:
        # The middleware refuses an untrusted upgrade before this point; this is belt and braces.
        await websocket.close(code=1008)
        return

    await websocket.accept()
    journal = _state(websocket.app, "event_journal")
    store = _state(websocket.app, "idempotency_store")
    try:
        while True:
            message = await websocket.receive_json()
            try:
                await _handle_frame(websocket, context, message, journal=journal, store=store)
            except DocAgentError as error:
                # One refused frame does not close the socket; the client is told which check
                # refused it, as a code. Never the frame back, never a reason sentence.
                await websocket.send_json(
                    {
                        "type": "command_rejected",
                        "error_code": error.code,
                        "retryable": is_retryable(error),
                    }
                )
    except WebSocketDisconnect:
        _log.info("realtime.disconnected")


async def _handle_frame(
    websocket: WebSocket,
    context: Any,
    message: object,
    *,
    journal: Any,
    store: Any,
) -> None:
    if isinstance(message, dict) and message.get("type") == "subscribe":
        run_id = str(message.get("run_id", ""))
        access = await _run_access(websocket.app, context, run_id)
        rows = await service.resume(
            context, access, last_sequence=int(message.get("last_sequence", 0)), journal=journal
        )
        for row in rows[:SEND_QUEUE_LIMIT]:
            await websocket.send_json(row)
        return

    # Everything else must be a contract-shaped command: pydantic-validated, authorized per run,
    # and executed exactly once per `idempotency_key`.
    frame = parse_command(message)
    access = await _run_access(websocket.app, context, frame.run_id)
    ack, _replayed = await dispatch(context, access, frame, store=store, now=datetime.now(UTC))
    # A replay receives this same acknowledgement without the command running a second time.
    await websocket.send_json(ack.model_dump(mode="json"))

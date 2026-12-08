"""`POST /api/v1/assistant/messages` and `GET /api/v1/assistant/messages/{message_id}`.

The POST does nothing long: it validates, authorizes (`qa:ask`, and the document under the
caller's ACL BEFORE anything is stored), meters (its own hourly quota and the queue
back-pressure), stores the user's turn, publishes `assistant.reply` with the message id only, and
answers 202. worker-agent produces the reply; the GET returns it to the one user who asked.

Never logged: the message, the reply, or anything derived from either.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Final

from docagent_shared import RequestContext
from fastapi import APIRouter, Depends, Request, status

from ..core.broker import guard_payload, identity_block, message_headers
from ..core.deps import (
    ContextDep,
    IdempotencyKeyDep,
    QuotaDep,
    get_adapter,
    get_document_repository,
    get_idempotency_store,
    get_publisher,
    get_rights_repository,
    get_settings,
    get_usage_counter,
)
from ..core.logging import StructuredLogger
from ..core.settings import Settings
from ..errors import Conflict, NotFound, ValidationFailed
from ..jobs.idempotency import remember, replay_or_reserve
from ..jobs.routing import ASSISTANT_ROUTE
from ..policy import Action, require_permission
from ..policy.backpressure import check_backpressure
from ..policy.tenant import require_scoped
from .metering import reserve_message, settle_if_stale
from .repository import AssistantTurn
from .schemas import AssistantMessage, AssistantMessageRequest, AssistantMessageState
from .service import readable_document, to_message

router = APIRouter(tags=["assistant"])
_log = StructuredLogger()

_ROUTE: Final = "POST /assistant/messages"
_DEPTH_UNKNOWN: Final = 10**9


def _repository(request: Request) -> Any:
    return get_adapter(request, "assistant_repository")


def _mint(prefix: str) -> str:
    # 24 hex characters: opaque, unguessable, and well inside the 64-char ResourceId.
    return f"{prefix}-{uuid.uuid4().hex[:24]}"


@router.post(
    "/assistant/messages",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AssistantMessage,
    summary="Send a message to the AI assistant",
)
async def post_message(
    request: Request,
    context: ContextDep,
    body: AssistantMessageRequest,
    quota_policy: QuotaDep,
    idempotency_key: IdempotencyKeyDep,
    settings: Annotated[Settings, Depends(get_settings)],
    publisher: Annotated[object, Depends(get_publisher)],
    store: Annotated[object, Depends(get_idempotency_store)],
    queue_depth: Annotated[int, Depends(assistant_queue_depth)],
    counter: Annotated[object, Depends(get_usage_counter)],
    document_repository: Annotated[object, Depends(get_document_repository)],
    rights_repository: Annotated[object, Depends(get_rights_repository)],
) -> AssistantMessage:
    # Role gate first: it reveals nothing about any object.
    require_permission(context, Action.QA_ASK)
    payload = body.model_dump(mode="json", exclude_none=True)
    replay = await replay_or_reserve(
        context,
        route=_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        store=store,  # type: ignore[arg-type]
    )
    if replay is not None:
        return AssistantMessage.model_validate_json(replay.response_json)
    if body.document_id:
        # BEFORE anything durable: an unreadable document is `not_found`, and nothing is stored.
        await readable_document(
            context,
            body.document_id,
            repository=document_repository,
            rights_repository=rights_repository,
        )
    repository = _repository(request)
    if body.conversation_id:
        await _assert_same_document(repository, context, body.conversation_id, body.document_id)
    check_backpressure(
        queue_depth, threshold=settings.queue_backpressure_threshold
    ).raise_if_rejected()
    await reserve_message(context, policy=quota_policy, counter=counter)
    now = datetime.now(UTC)
    turn = AssistantTurn(
        tenant_id=str(context.tenant_id),
        message_id=_mint("am"),
        conversation_id=body.conversation_id or _mint("conv"),
        owner_subject=context.user_id,
        owner_roles=tuple(sorted(role.value for role in context.roles)),
        acl_version=context.acl_version,
        locale=body.locale.value if body.locale else None,
        document_id=body.document_id,
        role="user",
        text=body.message,
        created_at=now,
    )
    if not await repository.insert_user_turn(turn):
        # No `users` row for the asker: the subject-erasure key could not be set, so nothing is
        # stored (closed). The account has to be provisioned before the assistant is usable.
        raise ValidationFailed(
            "the asker has no user record", field="user", reason_code="asker_not_registered"
        )
    await _publish(context, turn, publisher=publisher, repository=repository)
    message = to_message(turn, None)
    await remember(
        context,
        route=_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        response_json=message.model_dump_json(),
        status_code=status.HTTP_202_ACCEPTED,
        now=now,
        store=store,  # type: ignore[arg-type]
    )
    _log.info(
        "assistant.message.queued",
        run_id=turn.message_id,
        document_id=turn.document_id,
        queue_depth=queue_depth,
    )
    return message


async def assistant_queue_depth(request: Request) -> int:
    """`assistant.reply`'s own depth; an unknown depth is over the threshold (closed)."""
    probe = getattr(request.app.state, "assistant_queue_depth_probe", None)
    if probe is None:
        return _DEPTH_UNKNOWN
    try:
        return int(await probe())
    except Exception:  # noqa: BLE001 - an unreadable queue refuses new work rather than flood it.
        return _DEPTH_UNKNOWN


async def _assert_same_document(
    repository: Any, context: RequestContext, conversation_id: str, document_id: str | None
) -> None:
    """A conversation is about ONE document (or none): its history is replayed to the model, so
    mixing documents would show turns about document A while answering about document B."""
    held = await repository.conversation_documents(
        tenant_id=str(context.tenant_id),
        owner_subject=context.user_id,
        conversation_id=conversation_id,
    )
    if held and held != frozenset({document_id}):
        raise Conflict(
            "the conversation is about another document",
            reason_code="conversation_document_mismatch",
        )


async def _publish(
    context: RequestContext, turn: AssistantTurn, *, publisher: Any, repository: Any
) -> None:
    """References only: identity, message id, attempt. Validated against `assistant.reply.json`."""
    message = guard_payload(
        {
            "identity": identity_block(context, job_id=turn.message_id, run_id=turn.message_id),
            "message_id": turn.message_id,
            "attempt": turn.attempt,
        },
        routing_key=ASSISTANT_ROUTE.routing_key,
    )
    try:
        await publisher.publish(
            ASSISTANT_ROUTE.exchange, ASSISTANT_ROUTE.routing_key, message, message_headers(context)
        )
    except Exception:
        # The turn stays, settled as failed with a code: the user sees why, nothing is dropped.
        await repository.mark(
            tenant_id=turn.tenant_id,
            message_id=turn.message_id,
            state=AssistantMessageState.FAILED.value,
            error_code="publish_failed",
        )
        _log.error("assistant.message.publish_failed", run_id=turn.message_id)
        raise


@router.get(
    "/assistant/messages/{message_id}",
    response_model=AssistantMessage,
    summary="A message and, once answered, its reply",
)
async def get_message(
    request: Request,
    context: ContextDep,
    message_id: str,
    document_repository: Annotated[object, Depends(get_document_repository)],
    rights_repository: Annotated[object, Depends(get_rights_repository)],
) -> AssistantMessage:
    require_permission(context, Action.QA_ASK)
    scope = require_scoped({"tenant_id": str(context.tenant_id)}, context=context)
    repository = _repository(request)
    turn = await repository.get(tenant_id=scope["tenant_id"], message_id=message_id)
    # Another tenant's, another user's, or a reply id: all the same answer as "does not exist".
    if turn is None or turn.role != "user" or turn.owner_subject != context.user_id:
        raise NotFound("message not found", message_id=message_id)
    if turn.document_id:
        # The reply may quote the document: re-checked now, so a revoked grant hides it.
        await readable_document(
            context,
            turn.document_id,
            repository=document_repository,
            rights_repository=rights_repository,
            action=Action.DOCUMENT_READ,
        )
    turn = await settle_if_stale(repository, turn, now=datetime.now(UTC))
    reply = await repository.reply_for(tenant_id=turn.tenant_id, message_id=turn.message_id)
    return to_message(turn, reply)


__all__ = ["router"]

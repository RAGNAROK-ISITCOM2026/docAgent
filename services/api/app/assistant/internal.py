"""The two `/internal/v1` routes worker-agent drives for an assistant reply.

| route | worker port (`orchestrator/assistant.py`) |
| --- | --- |
| `GET /internal/v1/assistant/messages/{message_id}/context` | `AssistantContextPort.fetch` |
| `PUT /internal/v1/assistant/messages/{message_id}/reply`   | `AssistantReplyPort.store` |

Same trust checks as `internal_runs.py` (`_principal` against `API_INTERNAL_AGENT_SERVICE_IDS`,
`_tenant_of`, `_scoped`): peer on the worker network, the agent service identity, the tenant only
ever a WHERE clause; an unknown or foreign message is 404.

**The context is read AS THE ASKER, now.** The asker is rebuilt from the stored turn (subject,
roles) with the tenant's CURRENT ACL version, so a grant revoked since the message was sent
refuses the document part. The document is read through `documents.service.read_document_text`,
the reader's own ACL'd path, after a `qa:ask` read gate (which carries the art. 18 freeze). A
refusal is not an error here: the context answers `llm: null` with a code, and the worker stores
the turn `unavailable` with that code. The LLM target is resolved exactly as for a run
(`jobs.run_command.resolve_llm_target`), from the current activation; a document-less chat is
resolved at sensitivity `confidential` (the user's own words, sent deliberately; ADR 0023).

**The reply is filtered before it is stored.** A citation must name a block this route served for
this message (recorded in `served_blocks`); an action must have an allowlisted kind, the fields
that kind needs, and every id it names readable by the asker now. A failing citation or action is
DROPPED (and counted), never stored and never a reason to refuse the reply itself. Write-once: a
second reply for the same turn is acknowledged with `stored: false`.

```
GET /internal/v1/assistant/messages/{message_id}/context
    200 -> AssistantContext {message_id, conversation_id, attempt, text, locale, roles[],
           history[<=10 {role, text}], document_id, blocks[{block_id, page_number, text}],
           blocks_truncated, llm | null, llm_refusal_code}
    404 unknown / other tenant      409 reason_code=message_settled (already answered/failed)
    503 storage_unavailable (transient)
PUT /internal/v1/assistant/messages/{message_id}/reply
    body {state: answered, text<=8000, citations[block_id], action|null, model_id}
       | {state: failed|unavailable, error_code}
    200 -> {stored, citation_count, citations_dropped, action_kept}
```

Logged: identifiers, counts, codes. Never the message, the history, a block or the reply.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated, Any

from docagent_shared import AuthorizationError, RequestContext, Sensitivity
from fastapi import APIRouter, Body, Path, Request
from pydantic import ValidationError

from ..core.deps import get_adapter
from ..core.logging import StructuredLogger
from ..core.middleware import INTERNAL_PREFIX
from ..documents import service as documents
from ..errors import Conflict, NotFound, StorageUnavailable
from ..internal_exports import _current_acl_version
from ..internal_runs import _project_blocks
from ..internal_v1 import _principal, _scoped, _tenant_of
from ..jobs.run_command import PROVIDER_ID, resolve_llm_target
from ..policy import Action
from ..policy.quotas import DEFAULT_POLICY
from ..realtime.authorization import authorize_subscribe
from ..realtime.ws_router import _run_access
from .metering import record_spend, settle_if_stale
from .repository import AssistantTurn
from .schemas import (
    SETTLED_STATES,
    AssistantAction,
    AssistantAnswerIn,
    AssistantContext,
    AssistantMessageState,
    AssistantRefusalIn,
    ContextBlock,
    ContextTurn,
    ReplyStored,
)
from .service import (
    HISTORY_TURNS,
    action_shape_ok,
    keep_citations,
    provenance_of,
    readable_document,
    requester_context,
    select_blocks,
)

router = APIRouter(
    prefix=f"{INTERNAL_PREFIX}/assistant", tags=["internal"], include_in_schema=False
)
_log = StructuredLogger()

# A chat with no document carries only the user's own words, sent deliberately to the assistant.
DOCUMENTLESS_SENSITIVITY = Sensitivity.CONFIDENTIAL


def _repository(request: Request) -> Any:
    return get_adapter(request, "assistant_repository")


async def _user_turn(request: Request, message_id: str) -> tuple[Any, AssistantTurn]:
    principal = _principal(request, request.app.state.settings.internal_agent_service_ids)
    scoped = _scoped(_tenant_of(request), message_id=message_id)
    turn = await _repository(request).get(tenant_id=scoped["tenant_id"], message_id=message_id)
    if turn is None or turn.role != "user":
        raise NotFound("message not found", message_id=message_id)
    return principal, turn


async def _asker(request: Request, turn: AssistantTurn) -> RequestContext | None:
    """The asker NOW: still a member of the tenant (else None), at the current ACL version.

    Membership is re-read from PostgreSQL (`tenant_memberships`), the platform's own answer. The
    roles are the ones recorded at send time: roles arrive from `edge-auth` per request and the
    API stores none, so there is no current value to re-read here (ADR 0023, Consequences).
    """
    memberships = get_adapter(request, "tenant_memberships")
    tenants = await memberships.tenants_for(turn.owner_subject)
    if turn.tenant_id not in {str(tenant) for tenant in tenants}:
        return None
    current = await _current_acl_version(request, turn.tenant_id, turn.acl_version or "0")
    return requester_context(turn, acl_version=current)


def _settled() -> Conflict:
    return Conflict("message already settled", reason_code="message_settled")


async def _readable_history(
    request: Request, context: RequestContext, history: Sequence[AssistantTurn]
) -> tuple[AssistantTurn, ...]:
    """Turns whose document the asker may still read (not frozen, not erased) — others dropped."""
    repository = get_adapter(request, "document_repository")
    rights = getattr(request.app.state, "rights_repository", None)
    readable: dict[str, bool] = {}
    for document_id in {turn.document_id for turn in history if turn.document_id}:
        try:
            await readable_document(
                context, document_id, repository=repository, rights_repository=rights
            )
            readable[document_id] = True
        except NotFound:
            readable[document_id] = False
    return tuple(t for t in history if not t.document_id or readable.get(t.document_id, False))


class _DocumentPart:
    __slots__ = ("blocks", "frozen", "refusal", "sensitivity", "served", "truncated")

    def __init__(self) -> None:
        self.blocks: list[ContextBlock] = []
        self.served: list[dict[str, Any]] = []
        self.truncated = False
        self.sensitivity: object = DOCUMENTLESS_SENSITIVITY
        self.frozen = False
        self.refusal: str | None = None


async def _document_part(
    request: Request, context: RequestContext, turn: AssistantTurn
) -> _DocumentPart:
    part = _DocumentPart()
    if not turn.document_id:
        return part
    repository = get_adapter(request, "document_repository")
    rights = getattr(request.app.state, "rights_repository", None)
    try:
        # The `qa:ask` gate (freeze, quarantine, erasure, ACL), then the reader's own path.
        await readable_document(
            context, turn.document_id, repository=repository, rights_repository=rights
        )
        reader = getattr(request.app.state, "quarantine_writer", None)
        if reader is None:
            raise StorageUnavailable("object storage is not configured")
        version, payload = await documents.read_document_text(
            context,
            turn.document_id,
            None,
            repository=repository,
            reader=reader,
            rights_repository=rights,
        )
    except NotFound:
        # Fail CLOSED: no document text, no LLM call; the turn settles `unavailable`.
        part.refusal = "document_not_readable"
        return part
    row = await repository.get(
        filters={"tenant_id": str(context.tenant_id), "document_id": turn.document_id}
    )
    if row is None:
        part.refusal = "document_not_readable"
        return part
    projected, _ = _project_blocks(
        payload,
        document_id=turn.document_id,
        version_id=version.version_id,
        source_hash=version.content_hash,
        sensitivity=row.metadata.sensitivity.value,
    )
    chosen, part.truncated = select_blocks(projected, question=turn.text)
    part.blocks = [
        ContextBlock(block_id=b.block_id, page_number=b.page_number, text=b.text[:2000])
        for b in chosen
    ]
    part.served = [provenance_of(block) for block in chosen]
    part.sensitivity = row.metadata.sensitivity
    part.frozen = bool(row.acl.frozen or row.acl.access_blocked)
    return part


async def _llm_target(
    request: Request, context: RequestContext, part: _DocumentPart
) -> tuple[dict[str, Any] | None, str | None]:
    if part.refusal is not None:
        return None, part.refusal
    activation = await get_adapter(request, "provider_repository").get(
        tenant_id=str(context.tenant_id), provider_id=PROVIDER_ID
    )
    return resolve_llm_target(
        context,
        settings=request.app.state.settings,
        registry=get_adapter(request, "model_registry"),
        activation=activation,
        sensitivity=part.sensitivity,
        frozen=part.frozen,
        resolver=get_adapter(request, "dns_resolver"),
    )


@router.get("/messages/{message_id}/context", response_model=AssistantContext)
async def read_context(
    request: Request, message_id: Annotated[str, Path(max_length=64)]
) -> AssistantContext:
    principal, turn = await _user_turn(request, message_id)
    repository = _repository(request)
    turn = await settle_if_stale(repository, turn, now=datetime.now(UTC))
    if turn.state in {state.value for state in SETTLED_STATES}:
        raise _settled()
    context = await _asker(request, turn)
    if context is None:
        # No longer a member: nothing is read for them, no model is called.
        history: tuple[AssistantTurn, ...] = ()
        part = _DocumentPart()
        part.refusal = "asker_not_member"
    else:
        found = await repository.history(
            tenant_id=turn.tenant_id,
            owner_subject=turn.owner_subject,
            conversation_id=turn.conversation_id,
            document_id=turn.document_id,
            before=turn.created_at,
            limit=HISTORY_TURNS,
        )
        history = await _readable_history(request, context, found)
        part = await _document_part(request, context, turn)
    llm, refusal = (
        (None, part.refusal) if context is None else await _llm_target(request, context, part)
    )
    if not await repository.mark(
        tenant_id=turn.tenant_id,
        message_id=message_id,
        state=AssistantMessageState.RUNNING.value,
        served_blocks=part.served,
    ):
        raise _settled()
    _log.info(
        "internal.assistant.context_read",
        run_id=message_id,
        document_id=turn.document_id,
        service_id=principal.service_id,
        result_count=len(part.blocks),
        truncated=part.truncated,
        llm_bound=llm is not None,
        reason_code=refusal,
    )
    return AssistantContext(
        message_id=turn.message_id,
        conversation_id=turn.conversation_id,
        attempt=turn.attempt,
        text=turn.text,
        locale=turn.locale,  # type: ignore[arg-type]
        roles=turn.owner_roles,
        history=tuple(ContextTurn(role=t.role, text=t.text) for t in history),
        document_id=turn.document_id,
        blocks=tuple(part.blocks),
        blocks_truncated=part.truncated,
        llm=llm,
        llm_refusal_code=refusal,
    )


def _parsed_action(raw: dict[str, object] | None) -> AssistantAction | None:
    """The proposal in the contract's shape, or None: an unknown kind or field is dropped."""
    if raw is None:
        return None
    try:
        return AssistantAction.model_validate(raw)
    except ValidationError:
        return None


async def _kept_action(
    request: Request, context: RequestContext, raw: dict[str, object] | None
) -> AssistantAction | None:
    """The proposal if its kind is allowed and every id it names is readable now; else None."""
    action = _parsed_action(raw)
    if action is None or not action_shape_ok(action):
        return None
    try:
        if action.document_id:
            await readable_document(
                context,
                action.document_id,
                repository=get_adapter(request, "document_repository"),
                rights_repository=getattr(request.app.state, "rights_repository", None),
                action=Action.DOCUMENT_READ,
            )
        if action.run_id:
            access = await _run_access(request.app, context, action.run_id)
            authorize_subscribe(context, access)
    except (NotFound, AuthorizationError):
        return None
    return action


async def _record_spend(
    request: Request, turn: AssistantTurn, body: AssistantAnswerIn | AssistantRefusalIn
) -> None:
    """The call's tokens and cost onto the tenant's daily counters (counts only)."""
    tokens = body.prompt_tokens + body.completion_tokens
    if tokens == 0 and body.cost_micros == 0:
        return
    await record_spend(
        requester_context(turn, acl_version=turn.acl_version or "0"),
        tokens=tokens,
        cost_micros=body.cost_micros,
        policy=getattr(request.app.state, "quota_policy", DEFAULT_POLICY),
        counter=get_adapter(request, "usage_counter"),
    )


@router.put("/messages/{message_id}/reply", response_model=ReplyStored)
async def store_reply(
    request: Request,
    message_id: Annotated[str, Path(max_length=64)],
    body: Annotated[AssistantAnswerIn | AssistantRefusalIn, Body(discriminator="state")],
) -> ReplyStored:
    principal, turn = await _user_turn(request, message_id)
    repository = _repository(request)
    if await repository.reply_for(tenant_id=turn.tenant_id, message_id=message_id) is not None:
        return ReplyStored(stored=False, citation_count=0, citations_dropped=0, action_kept=False)
    await _record_spend(request, turn, body)
    if isinstance(body, AssistantRefusalIn):
        if not await repository.mark(
            tenant_id=turn.tenant_id,
            message_id=message_id,
            state=body.state,
            error_code=body.error_code,
        ):
            raise _settled()
        _log.info(
            "internal.assistant.refused",
            run_id=message_id,
            service_id=principal.service_id,
            state=body.state,
            error_code=body.error_code,
        )
        return ReplyStored(stored=True, citation_count=0, citations_dropped=0, action_kept=False)
    context = await _asker(request, turn)
    citations, dropped = keep_citations(body.citations, turn.served_blocks)
    action = None if context is None else await _kept_action(request, context, body.action)
    now = datetime.now(UTC)
    outcome = await repository.store_reply(
        AssistantTurn(
            tenant_id=turn.tenant_id,
            message_id=f"ar-{uuid.uuid4().hex[:24]}",
            conversation_id=turn.conversation_id,
            owner_subject=turn.owner_subject,
            owner_roles=turn.owner_roles,
            acl_version=turn.acl_version,
            locale=turn.locale,
            document_id=turn.document_id,
            role="assistant",
            reply_to=turn.message_id,
            text=body.text,
            citations=tuple(citations),
            action=None if action is None else action.model_dump(mode="json", exclude_none=True),
            model_id=body.model_id,
            state=AssistantMessageState.ANSWERED.value,
            created_at=now,
            answered_at=now,
        )
    )
    if outcome == "unknown":
        raise NotFound("message not found", message_id=message_id)
    _log.info(
        "internal.assistant.answered",
        run_id=message_id,
        service_id=principal.service_id,
        outcome=outcome,
        result_count=len(citations),
        dropped_count=dropped + (1 if body.action is not None and action is None else 0),
        model=body.model_id,
    )
    return ReplyStored(
        stored=outcome == "stored",
        citation_count=len(citations),
        citations_dropped=dropped,
        action_kept=action is not None,
    )


__all__ = ["DOCUMENTLESS_SENSITIVITY", "router"]

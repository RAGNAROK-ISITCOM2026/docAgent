"""The assistant's rules, kept out of the routes so they can be tested without HTTP.

* **Who may ask.** `qa:ask` (reader, editor, reviewer, tenant_admin). `platform_admin` and
  `auditor` hold no content action and cannot use the assistant.
* **About a document, only if readable, and checked first.** With `document_id`, the document is
  read under `qa:ask` before anything is stored (quarantine, erasure, art. 18 freeze and the ACL
  all refuse it, as 404), again when the worker asks for the context, and again before a reply
  that proposes an action naming it is stored.
* **A reply grants nothing.** Citations are kept only if they point at a block the context route
  actually served for that message; an action is kept only if its kind is in the allowlist and
  every id it names is readable by the asker now. Anything else is dropped, never stored.
* **Chat skips review, reports do not.** A reply is labelled `reviewed: false` and is never a
  report: it cannot settle a run or reach an export (ADR 0023).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from docagent_shared import AuthorizationError, CorrelationId, RequestContext, Role, RunId, TenantId

from ..core.logging import StructuredLogger
from ..documents import service as documents
from ..errors import NotFound
from ..policy import Action
from .repository import AssistantTurn
from .schemas import (
    MAX_CITATIONS,
    ActionKind,
    AssistantAction,
    AssistantMessage,
    AssistantMessageState,
    AssistantReply,
)

_log = StructuredLogger()

HISTORY_TURNS: Final = 10
MAX_CONTEXT_BLOCKS: Final = 40
MAX_CONTEXT_CHARS: Final = 24_000
MAX_BLOCK_CHARS: Final = 2_000
_ROLE_VALUES: Final = frozenset(role.value for role in Role)
_WORD: Final = re.compile(r"\w{3,}", re.UNICODE)


def requester_context(turn: AssistantTurn, *, acl_version: str) -> RequestContext:
    """The asker as recorded at send time, with the tenant's CURRENT ACL version."""
    return RequestContext(
        tenant_id=TenantId(turn.tenant_id),
        user_id=turn.owner_subject,
        roles=frozenset(Role(role) for role in turn.owner_roles if role in _ROLE_VALUES),
        acl_version=acl_version,
        corpus_id="default",
        run_id=RunId(turn.message_id),
        correlation_id=CorrelationId(f"cid-{turn.message_id}"[:64]),
    )


async def readable_document(
    context: RequestContext,
    document_id: str,
    *,
    repository: Any,
    rights_repository: Any,
    action: Action = Action.QA_ASK,
) -> Any:
    """`read_document` with every refusal (role, ACL, freeze, erasure, quarantine) as `not_found`."""
    try:
        return await documents.read_document(
            context,
            document_id,
            repository=repository,
            rights_repository=rights_repository,
            action=action,
        )
    except AuthorizationError:
        raise NotFound("document not found", document_id=document_id) from None


def to_message(turn: AssistantTurn, reply: AssistantTurn | None) -> AssistantMessage:
    """The public projection: the asker's own turn and, once answered, its reply."""
    answered = None
    if reply is not None and turn.state == AssistantMessageState.ANSWERED.value:
        answered = AssistantReply(
            text=reply.text,
            citations=tuple(reply.citations),  # type: ignore[arg-type]
            action=AssistantAction.model_validate(reply.action) if reply.action else None,
            model_id=reply.model_id or "unknown-model",
            reviewed=False,
        )
    return AssistantMessage(
        message_id=turn.message_id,
        conversation_id=turn.conversation_id,
        state=AssistantMessageState(turn.state),
        created_at=turn.created_at,
        reply=answered,
        error_code=turn.error_code,
    )


# --------------------------------------------------------------------------- context blocks


def _terms(text: str) -> set[str]:
    return {word.lower() for word in _WORD.findall(text)}


def select_blocks(blocks: Sequence[Any], *, question: str) -> tuple[list[Any], bool]:
    """The most relevant blocks for the question, within a char budget, in reading order.

    Lexical overlap with the question ranks them; ties keep reading order, so a question with no
    overlapping word gets the opening of the document rather than nothing. Bounded twice: block
    count and total characters. Returns the kept blocks and whether anything was left out.
    """
    asked = _terms(question)
    ranked = sorted(
        enumerate(blocks),
        key=lambda pair: (-len(asked & _terms(pair[1].text)), pair[0]),
    )
    kept: list[tuple[int, Any]] = []
    budget = MAX_CONTEXT_CHARS
    for index, block in ranked:
        size = min(len(block.text), MAX_BLOCK_CHARS)
        if len(kept) >= MAX_CONTEXT_BLOCKS or size > budget:
            continue
        kept.append((index, block))
        budget -= size
    kept.sort(key=lambda pair: pair[0])
    return [block for _, block in kept], len(kept) < len(blocks)


def provenance_of(block: Any) -> dict[str, Any]:
    """Identifiers only: what a citation of this block will say. Never the text."""
    return {
        "document_id": block.document_id,
        "version_id": block.version_id,
        "source_hash": block.source_hash,
        "page_number": block.page_number,
        "block_id": block.block_id,
    }


# --------------------------------------------------------------------------- reply filtering


def keep_citations(
    block_ids: Sequence[str], served: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """Citations that name a block served for this message; the rest are dropped and counted."""
    by_id = {str(block.get("block_id")): dict(block) for block in served}
    kept: list[dict[str, Any]] = []
    for block_id in block_ids:
        provenance = by_id.get(block_id)
        if provenance is not None and provenance not in kept and len(kept) < MAX_CITATIONS:
            kept.append(provenance)
    return kept, len(block_ids) - len(kept)


def action_shape_ok(action: AssistantAction) -> bool:
    """The fields each kind needs. A proposal missing them is not a proposal a button can make."""
    match action.kind:
        case ActionKind.START_ANALYSIS:
            return action.document_id is not None
        case ActionKind.OPEN_REVIEW:
            return action.run_id is not None
        case ActionKind.EXPORT:
            return action.run_id is not None and action.format is not None
        case ActionKind.NAVIGATE:
            return action.target is not None
    return False  # pragma: no cover - the enum is closed


def log_fields(turn: AssistantTurn) -> dict[str, object]:
    """Identifiers and codes only, never `text`."""
    return {
        "tenant_id": turn.tenant_id,
        "run_id": turn.message_id,
        "document_id": turn.document_id,
        "state": turn.state,
        "attempt": turn.attempt,
    }


__all__ = [
    "HISTORY_TURNS",
    "MAX_CONTEXT_BLOCKS",
    "MAX_CONTEXT_CHARS",
    "action_shape_ok",
    "keep_citations",
    "log_fields",
    "provenance_of",
    "readable_document",
    "requester_context",
    "select_blocks",
    "to_message",
]

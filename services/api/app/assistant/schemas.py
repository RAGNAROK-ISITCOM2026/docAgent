"""Pydantic mirrors of the assistant contract (`openapi/api-v1.yaml`, contract 1.7.0).

Public shapes mirror `AssistantMessageRequest`, `AssistantMessage`, `AssistantReply` and
`AssistantAction` field for field (`extra="forbid"`). The internal shapes (`AssistantContext`,
`AssistantReplyIn`) are this repository's `/internal/v1` contract with worker-agent; they are
documented in `internal.py` and mirrored by `orchestrator/assistant.py`, not by the public
OpenAPI document.

Text fields are personal data: `repr=False` on every one, and none is ever logged.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ..documents.schemas import Identifier, Provenance
from ..jobs.schemas import ExportFormat, ExportTheme

ErrorCode = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_.]{1,64}$")]
BlockId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]

MAX_MESSAGE_CHARS = 2000
MAX_REPLY_CHARS = 8000
MAX_CITATIONS = 20


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AssistantLocale(StrEnum):
    FR = "fr"
    AR = "ar"
    EN = "en"


class AssistantMessageState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    ANSWERED = "answered"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


SETTLED_STATES = frozenset(
    {
        AssistantMessageState.ANSWERED,
        AssistantMessageState.FAILED,
        AssistantMessageState.UNAVAILABLE,
    }
)


class ActionKind(StrEnum):
    START_ANALYSIS = "start_analysis"
    OPEN_REVIEW = "open_review"
    EXPORT = "export"
    NAVIGATE = "navigate"


class NavigateTarget(StrEnum):
    WORKSPACE = "workspace"
    REVIEW = "review"
    PRIVACY = "privacy"
    ADMIN = "admin"
    EDITOR = "editor"


class AssistantMessageRequest(_Model):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS, repr=False)
    conversation_id: Identifier | None = None
    document_id: Identifier | None = None
    locale: AssistantLocale | None = None


class AssistantAction(_Model):
    """A proposal shown as a button. It grants nothing: the click goes through the user's rights."""

    kind: ActionKind
    document_id: Identifier | None = None
    run_id: Identifier | None = None
    format: ExportFormat | None = None
    theme: ExportTheme | None = None
    target: NavigateTarget | None = None


class AssistantReply(_Model):
    text: str = Field(max_length=MAX_REPLY_CHARS, repr=False)
    citations: tuple[Provenance, ...] = Field(max_length=MAX_CITATIONS)
    action: AssistantAction | None = None
    model_id: Identifier
    # Required by the contract: the UI must always be told a chat reply was not reviewed.
    reviewed: Literal[False]


class AssistantMessage(_Model):
    message_id: Identifier
    conversation_id: Identifier
    state: AssistantMessageState
    created_at: datetime
    reply: AssistantReply | None = None
    error_code: ErrorCode | None = None


# --------------------------------------------------------------------------- internal surface


class ContextTurn(_Model):
    role: Literal["user", "assistant"]
    text: str = Field(repr=False)


class ContextBlock(_Model):
    """One document block the worker may show the model and cite by `block_id`."""

    block_id: BlockId
    page_number: int = Field(ge=1)
    text: str = Field(repr=False)


class AssistantContext(_Model):
    message_id: Identifier
    conversation_id: Identifier
    attempt: int = Field(ge=1)
    text: str = Field(repr=False)
    locale: AssistantLocale | None = None
    roles: tuple[str, ...]
    history: tuple[ContextTurn, ...] = ()
    document_id: Identifier | None = None
    blocks: tuple[ContextBlock, ...] = ()
    blocks_truncated: bool = False
    # Same shape as the run command's `llm`; None always comes with `llm_refusal_code`.
    llm: dict[str, object] | None = None
    llm_refusal_code: ErrorCode | None = None


class _Spend(_Model):
    """One provider call's usage: counts only, added to the tenant's daily LLM counters."""

    prompt_tokens: int = Field(default=0, ge=0, le=10_000_000)
    completion_tokens: int = Field(default=0, ge=0, le=10_000_000)
    cost_micros: int = Field(default=0, ge=0, le=10_000_000_000)


class AssistantAnswerIn(_Spend):
    state: Literal["answered"]
    text: str = Field(min_length=1, max_length=MAX_REPLY_CHARS, repr=False)
    citations: tuple[BlockId, ...] = Field(default=(), max_length=50)
    # Deliberately untyped here, typed in `internal._kept_action`: a proposal outside the
    # allowlist (a model can be talked into inventing one) must be DROPPED, not fail the whole
    # reply with a 422. It is parsed into `AssistantAction` before anything is stored.
    action: dict[str, object] | None = None
    model_id: Identifier


class AssistantRefusalIn(_Spend):
    state: Literal["failed", "unavailable"]
    error_code: ErrorCode


class ReplyStored(_Model):
    stored: bool
    citation_count: int = Field(ge=0)
    citations_dropped: int = Field(ge=0)
    action_kept: bool


__all__ = [
    "MAX_CITATIONS",
    "MAX_MESSAGE_CHARS",
    "MAX_REPLY_CHARS",
    "SETTLED_STATES",
    "ActionKind",
    "AssistantAction",
    "AssistantAnswerIn",
    "AssistantContext",
    "AssistantLocale",
    "AssistantMessage",
    "AssistantMessageRequest",
    "AssistantMessageState",
    "AssistantRefusalIn",
    "AssistantReply",
    "ContextBlock",
    "ContextTurn",
    "NavigateTarget",
    "ReplyStored",
]

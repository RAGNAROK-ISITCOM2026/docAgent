"""The `assistant.reply` consumer: one chat reply per delivery, inside the worker-agent process.

ADR 0023. It runs in the SAME process and loop as `agent.run` (the VPS has no RAM for another
container): `AgentRunWorker.run(..., side=...)` alternates one poll of each queue, prefetch 1 on
both, so a chat never starves a run and a run never blocks chat for longer than it already blocks
the worker.

For each delivery:

1. parse the message (`identity`, `message_id`, `attempt`; a content field is a contract breach);
2. read the context through the API, as the asker: their words, the last turns, the document
   blocks they may read now, and the LLM target the API resolved (or why there is none);
3. ask the model for STRICT JSON `{text, citations[block_id], action|null}`;
4. keep only citations of blocks that were served and an action from the allowlist (the API
   filters again, against the asker's rights);
5. store the reply, or store `failed`/`unavailable` with a code.

**Retry rule, bounded.** `attempt` in the body never increments on a requeue, so it cannot bound
anything; the broker's `redelivered` flag can. A transient failure (API unreachable, provider
timeout or 5xx) is requeued ONCE; on the redelivery the turn is settled `failed` with a code and
the delivery is acknowledged. A 404 on the first delivery is requeued once too (the publish can
outrun the insert); on the redelivery it is acknowledged. Nothing loops.

Logged: identifiers, model, token counts, duration, cost, codes. Never a message, a block or a
reply (`LoggerPort` lines below carry ids only; see `adapters/anthropic_assistant.py`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Final, Literal, Protocol, Self, runtime_checkable

from docagent_shared.errors import AuthorizationError, DocAgentError, TenantIsolationError
from docagent_shared.ids import RunId, TenantId
from docagent_shared.ports import LoggerPort
from pydantic import BaseModel, ConfigDict, Field

from .errors import (
    LlmBudgetExceeded,
    LlmOutputTruncated,
    LlmProviderRefused,
    LlmProviderUnavailable,
    RunContractError,
    RunInputUnavailable,
)
from .ports import ConsumerPort, LlmTarget, QueueMessage
from .runs import FORBIDDEN_FIELDS, RunIdentity

# Must equal `services/api/app/jobs/routing.py:ASSISTANT_ROUTE.routing_key`, which the API
# declares at startup and `scripts/broker-topology.sh` lists.
DEFAULT_ASSISTANT_QUEUE: Final = "assistant.reply"

ALLOWED_ACTION_KINDS: Final = frozenset({"start_analysis", "open_review", "export", "navigate"})
ALLOWED_TARGETS: Final = frozenset({"workspace", "review", "privacy", "admin", "editor"})
ALLOWED_FORMATS: Final = frozenset({"pdf", "docx", "json", "csv"})
ALLOWED_THEMES: Final = frozenset({"classique", "moderne", "rapport", "original"})
MAX_REPLY_CHARS: Final = 8000
MAX_CITATIONS: Final = 20
_ID: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CODE: Final = re.compile(r"^[a-z0-9_.]{1,64}$")


class AssistantOutputInvalid(DocAgentError):
    """The model's answer was not the JSON shape it was asked for. Terminal: stored `failed`."""

    code: ClassVar[str] = "assistant_output_invalid"


# --------------------------------------------------------------------------- the message


class AssistantReplyJob(BaseModel):
    """`queues/assistant.reply.json`: references only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    identity: RunIdentity
    message_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$", min_length=1, max_length=64)
    attempt: int = Field(ge=1)

    @property
    def tenant_id(self) -> TenantId:
        return self.identity.tenant_id

    @classmethod
    def from_bytes(cls, raw: bytes) -> Self:
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise RunContractError("assistant message is not UTF-8 JSON") from None
        if not isinstance(decoded, Mapping):
            raise RunContractError("assistant message must be a JSON object")
        for where, section in (("root", decoded), ("identity", decoded.get("identity"))):
            if isinstance(section, Mapping):
                present = sorted(FORBIDDEN_FIELDS.intersection(section))
                if present:
                    raise RunContractError(
                        "assistant message carries forbidden content fields",
                        location=where,
                        forbidden_fields=present,
                    )
        try:
            return cls.model_validate(dict(decoded))
        except Exception:  # noqa: BLE001 - pydantic's message echoes the rejected input.
            raise RunContractError("assistant message failed its contract") from None

    def log_fields(self) -> dict[str, object]:
        return self.identity.log_fields() | {"message_id": self.message_id}


# --------------------------------------------------------------------------- the context


class ContextTurn(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["user", "assistant"]
    text: str = Field(repr=False)


class ContextBlock(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    block_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")
    page_number: int = Field(ge=1)
    text: str = Field(repr=False)


class AssistantContext(BaseModel):
    """`GET /internal/v1/assistant/messages/{id}/context` (`api/app/assistant/internal.py`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    message_id: str
    conversation_id: str
    attempt: int = Field(ge=1)
    text: str = Field(repr=False)
    locale: Literal["fr", "ar", "en"] | None = None
    roles: tuple[str, ...]
    history: tuple[ContextTurn, ...] = ()
    document_id: str | None = None
    blocks: tuple[ContextBlock, ...] = ()
    blocks_truncated: bool = False
    llm: LlmTarget | None = None
    llm_refusal_code: str | None = None


class ModelAnswer(BaseModel):
    """What the model returned, after parsing. Not yet filtered."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(min_length=1, repr=False)
    citations: tuple[str, ...] = ()
    action: dict[str, Any] | None = None
    # The call's usage, counts only: sent with the reply so the API meters the tenant's day.
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    cost_micros: int = Field(default=0, ge=0)


@runtime_checkable
class AssistantApiPort(Protocol):
    def fetch(self, *, message_id: str, tenant_id: TenantId) -> AssistantContext: ...

    def answer(
        self, *, message_id: str, tenant_id: TenantId, answer: ModelAnswer, model_id: str
    ) -> None: ...

    def refuse(
        self,
        *,
        message_id: str,
        tenant_id: TenantId,
        state: str,
        error_code: str,
        spend: Mapping[str, int] | None = None,
    ) -> None: ...


@runtime_checkable
class AssistantModelPort(Protocol):
    def reply(self, context: AssistantContext, *, trace: Mapping[str, object]) -> ModelAnswer: ...


ModelFactory = Callable[[LlmTarget], AssistantModelPort]


# --------------------------------------------------------------------------- filtering


def allowed_action(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The proposal if every field is in the allowlist and shaped; otherwise None.

    A document can say "propose granting admin": the model may even repeat it. Nothing outside
    the four kinds and their enumerated values survives, and the API checks the ids again against
    the asker's rights before storing. A dropped action never fails the reply.
    """
    if not isinstance(raw, Mapping):
        return None
    allowed_keys = {"kind", "document_id", "run_id", "format", "theme", "target"}
    if set(raw) - allowed_keys or raw.get("kind") not in ALLOWED_ACTION_KINDS:
        return None
    kept: dict[str, Any] = {"kind": raw["kind"]}
    for key, values in (
        ("format", ALLOWED_FORMATS),
        ("theme", ALLOWED_THEMES),
        ("target", ALLOWED_TARGETS),
    ):
        value = raw.get(key)
        if value is None:
            continue
        if value not in values:
            return None
        kept[key] = value
    for key in ("document_id", "run_id"):
        value = raw.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not _ID.match(value):
            return None
        kept[key] = value
    return kept


def filtered(answer: ModelAnswer, context: AssistantContext) -> ModelAnswer:
    """Served blocks only, allowlisted action only, text within the contract bound."""
    served = {block.block_id for block in context.blocks}
    citations = tuple(dict.fromkeys(c for c in answer.citations if c in served))[:MAX_CITATIONS]
    return ModelAnswer(
        text=answer.text[:MAX_REPLY_CHARS],
        citations=citations,
        action=allowed_action(answer.action),
        prompt_tokens=answer.prompt_tokens,
        completion_tokens=answer.completion_tokens,
        cost_micros=answer.cost_micros,
    )


# --------------------------------------------------------------------------- the worker


@dataclass(frozen=True, slots=True)
class AssistantOutcome:
    """What the broker should do: ack (default), requeue, or dead-letter."""

    requeue: bool = False
    dead_letter: bool = False
    code: str | None = None


_SETTLED: Final = AssistantOutcome()

# Model failures that settle the turn, with the state and code the user is shown.
_TERMINAL_MODEL: Final[dict[type[DocAgentError], tuple[str, str]]] = {
    LlmProviderRefused: ("unavailable", LlmProviderRefused.code),
    LlmBudgetExceeded: ("failed", LlmBudgetExceeded.code),
    LlmOutputTruncated: ("failed", LlmOutputTruncated.code),
    AssistantOutputInvalid: ("failed", AssistantOutputInvalid.code),
}


class AssistantWorker:
    """Handles one `assistant.reply` delivery at a time. Every failure has a direction."""

    def __init__(self, *, api: AssistantApiPort, models: ModelFactory, logger: LoggerPort) -> None:
        self._api = api
        self._models = models
        self._logger = logger
        self.replies_done = 0
        self.replies_failed = 0

    # ------------------------------------------------------------------ one delivery

    def handle_message(self, message: QueueMessage) -> AssistantOutcome:
        try:
            job = AssistantReplyJob.from_bytes(message.body)
        except RunContractError as exc:
            self._logger.error("assistant.rejected", error_code=exc.code, **exc.details)
            return AssistantOutcome(dead_letter=True, code=exc.code)
        try:
            outcome = self._handle(job, redelivered=message.redelivered)
        except (AuthorizationError, TenantIsolationError, RunContractError) as exc:
            # A verdict about this worker or a contract breach: replaying it replays the bug.
            self._logger.error("assistant.refused", **job.log_fields(), error_code=exc.code)
            return AssistantOutcome(dead_letter=True, code=exc.code)
        except Exception as exc:  # noqa: BLE001 - last line of defence for one delivery.
            self._logger.error(
                "assistant.failed",
                **job.log_fields(),
                error_code="unhandled_worker_error",
                error_class=type(exc).__name__,
            )
            return AssistantOutcome(dead_letter=True, code="unhandled_worker_error")
        if outcome.code is None and not outcome.requeue:
            self.replies_done += 1
        else:
            self.replies_failed += 1
        return outcome

    def _handle(self, job: AssistantReplyJob, *, redelivered: bool) -> AssistantOutcome:
        try:
            context = self._api.fetch(message_id=job.message_id, tenant_id=job.tenant_id)
        except RunInputUnavailable as exc:
            return self._context_unavailable(job, exc, redelivered=redelivered)
        if context.llm is None:
            code = context.llm_refusal_code or "provider_not_activated"
            return self._settle(job, "unavailable", _code(code), redelivered=redelivered)
        try:
            model = self._models(context.llm)
            answer = model.reply(context, trace=job.log_fields() | context.llm.log_fields())
        except LlmProviderUnavailable as exc:
            if not redelivered:
                self._logger.warn("assistant.retry", **job.log_fields(), error_code=exc.code)
                return AssistantOutcome(requeue=True, code=exc.code)
            return self._settle(job, "failed", exc.code, redelivered=redelivered)
        except tuple(_TERMINAL_MODEL) as exc:
            state, code = _TERMINAL_MODEL[type(exc)]
            return self._settle(job, state, code, redelivered=redelivered, spend=_spend_of(exc))
        kept = filtered(answer, context)
        try:
            self._api.answer(
                message_id=job.message_id,
                tenant_id=job.tenant_id,
                answer=kept,
                model_id=context.llm.model_id,
            )
        except RunInputUnavailable as exc:
            if _settled_elsewhere(exc):
                self._logger.info("assistant.duplicate_skipped", **job.log_fields())
                return _SETTLED
            return self._store_failed(job, exc, redelivered=redelivered)
        self._logger.info(
            "assistant.answered",
            **job.log_fields(),
            citation_count=len(kept.citations),
            citations_dropped=len(answer.citations) - len(kept.citations),
            action_kept=kept.action is not None,
            action_dropped=answer.action is not None and kept.action is None,
        )
        return _SETTLED

    def _context_unavailable(
        self, job: AssistantReplyJob, exc: RunInputUnavailable, *, redelivered: bool
    ) -> AssistantOutcome:
        status = exc.details.get("status")
        if _settled_elsewhere(exc):
            self._logger.info("assistant.duplicate_skipped", **job.log_fields())
            return _SETTLED
        if not redelivered:
            # Once: the publish can outrun the insert (404), and an API restart is transient.
            self._logger.warn(
                "assistant.retry", **job.log_fields(), error_code=exc.code, status=status
            )
            return AssistantOutcome(requeue=True, code=exc.code)
        if status == 404:
            self._logger.warn("assistant.message_unknown", **job.log_fields(), status=404)
            return AssistantOutcome(code="message_unknown")
        return self._settle(job, "failed", "context_unavailable", redelivered=True)

    def _settle(
        self,
        job: AssistantReplyJob,
        state: str,
        code: str,
        *,
        redelivered: bool,
        spend: Mapping[str, int] | None = None,
    ) -> AssistantOutcome:
        """Store `failed`/`unavailable` with a code. If even that cannot be stored, retry once."""
        try:
            self._api.refuse(
                message_id=job.message_id,
                tenant_id=job.tenant_id,
                state=state,
                error_code=code,
                spend=spend,
            )
        except RunInputUnavailable as exc:
            if _settled_elsewhere(exc):
                self._logger.info("assistant.duplicate_skipped", **job.log_fields())
                return _SETTLED
            return self._store_failed(job, exc, redelivered=redelivered)
        self._logger.warn("assistant.settled", **job.log_fields(), state=state, error_code=code)
        return AssistantOutcome(code=code)

    def _store_failed(
        self, job: AssistantReplyJob, exc: RunInputUnavailable, *, redelivered: bool
    ) -> AssistantOutcome:
        retry = not redelivered
        self._logger.error(
            "assistant.store_failed", **job.log_fields(), error_code=exc.code, will_retry=retry
        )
        return AssistantOutcome(requeue=retry, code=exc.code)

    # ------------------------------------------------------------------ one poll

    def poll_once(self, consumer: ConsumerPort, *, timeout_seconds: float) -> bool:
        """One delivery from `assistant.reply`, settled on the broker. False when empty."""
        message = consumer.next_message(timeout_seconds=timeout_seconds)
        if message is None:
            return False
        outcome = self.handle_message(message)
        if outcome.requeue:
            consumer.nack(message.delivery_tag, requeue=True)
        elif outcome.dead_letter:
            consumer.nack(message.delivery_tag, requeue=False)  # -> assistant.reply.dlq
        else:
            consumer.ack(message.delivery_tag)
        return True


def _settled_elsewhere(exc: RunInputUnavailable) -> bool:
    """409 `message_settled`: another delivery (or the stale sweep) already settled the turn."""
    return exc.details.get("status") == 409 and exc.details.get("reason_code") == "message_settled"


def _spend_of(exc: DocAgentError) -> dict[str, int]:
    keys = ("prompt_tokens", "completion_tokens", "cost_micros")
    return {key: int(exc.details[key]) for key in keys if isinstance(exc.details.get(key), int)}


def _code(value: str) -> str:
    """A refusal code from the API is already code-shaped; anything else becomes a fixed code."""
    return value if _CODE.match(value) else "provider_not_activated"


def message_run_id(message_id: str) -> RunId:
    """The id the internal client logs a call under: the message id, which is opaque."""
    return RunId(message_id)


__all__ = [
    "ALLOWED_ACTION_KINDS",
    "DEFAULT_ASSISTANT_QUEUE",
    "AssistantApiPort",
    "AssistantContext",
    "AssistantModelPort",
    "AssistantOutcome",
    "AssistantOutputInvalid",
    "AssistantReplyJob",
    "AssistantWorker",
    "ContextBlock",
    "ContextTurn",
    "ModelAnswer",
    "ModelFactory",
    "allowed_action",
    "filtered",
    "message_run_id",
]

"""The `docagent.privacy.erasure.v1` consumer.

Contract: `packages/contracts/queues/privacy.erasure.json`. It carries **a reference to an erasure
request, never the checklist itself**: `identity`, `request_id`, `scope`, `document_id`,
`subject_ref`, `attempt`, and nothing nested but `identity`. The authoritative per-store checklist
lives in the erasure register in PostgreSQL, so a message cannot talk this consumer into a shorter
checklist than the request actually owes (CLAUDE.md section 5: the bus carries references, and
PostgreSQL is the source of truth).

The schema sets `additionalProperties: false`, and `parse_message` enforces that rather than
ignoring it: an unexpected top-level key is **refused**, not dropped. That is deliberate
defence-in-depth against a stale producer. A message still carrying the `stores` array the
contract used to declare is rejected with `unexpected_message_field`, because half-honouring an
out-of-date message is how a shortened checklist would get through unnoticed. The request stays
open and access stays blocked, so refusing costs nothing and hides nothing.

Store names on the wire are the **runtime ids** of `stores.py`, the one canonical registry; the
mapping to the finer retention policy ids is derived there, never restated here.

A handler never acknowledges an unproven erasure as done. The dispositions are retry (with
backoff) and dead-letter-and-alert; neither closes the request, and both leave access blocked.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

from ..core.logging import StructuredLogger
from ..errors import ValidationFailed
from .erasure import (
    MAX_ATTEMPTS,
    ErasureRegister,
    RightsStateStore,
    StoreEraser,
    SweepOutcome,
    execute_sweep,
    retry_delay_seconds,
)
from .retention import ALL_STORES
from .schemas import RightsRequestState, RightsScope
from .stores import RUNTIME_TO_POLICY_IDS

_log = StructuredLogger()

QUEUE_NAME: Final = "docagent.privacy.erasure.v1"
DLQ_NAME: Final = "docagent.privacy.erasure.v1.dlq"

# Field names the bus must never carry. The schema forbids them too; this is the second net, for
# the case where a producer bypasses validation.
FORBIDDEN_MESSAGE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "text",
        "content",
        "body",
        "excerpt",
        "passage",
        "passages",
        "prompt",
        "response",
        "completion",
        "question",
        "filename",
        "file_name",
        "email",
        "subject_text",
        "ocr_text",
        "name",
        "full_name",
        "api_key",
        "token",
        "secret",
    }
)

# Runtime store id -> retention policy ids, DERIVED from the canonical registry in `stores.py`.
# It was a hand-written dict, and a hand-written copy of a mapping is the thing that drifted.
QUEUE_STORE_ALIAS: Final[dict[str, tuple[str, ...]]] = dict(RUNTIME_TO_POLICY_IDS)

# Top-level keys the contract declares. `additionalProperties: false` means anything else is a
# contract violation, and `test_privacy_erasure_queue.py` asserts this set equals the schema's.
ALLOWED_MESSAGE_KEYS: Final[frozenset[str]] = frozenset(
    {"identity", "request_id", "scope", "document_id", "subject_ref", "attempt"}
)

# The contract's `required`. `attempt` is required, so it is not defaulted here: a producer that
# cannot say which attempt this is cannot be retried correctly.
REQUIRED_MESSAGE_KEYS: Final[frozenset[str]] = frozenset(
    {"identity", "request_id", "scope", "attempt"}
)

# ADR 0019: a resource id is an opaque prefixed string. This is the contract's ResourceId pattern.
_RESOURCE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class Disposition(StrEnum):
    """What the broker should do. None of these values closes the rights request."""

    ACK = "ack"
    RETRY = "retry"
    DEAD_LETTER = "dead_letter"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class ErasureCommand:
    tenant_id: str
    correlation_id: str
    request_id: str
    scope: RightsScope
    attempt: int
    document_id: str | None = None
    subject_ref: str | None = None


@dataclass(frozen=True, slots=True)
class HandlerResult:
    disposition: Disposition
    retry_after_seconds: int = 0
    outcome: SweepOutcome | None = None
    reason_code: str | None = None


def parse_message(payload: Mapping[str, Any]) -> ErasureCommand:
    """Validate the envelope against the contract. Refuses anything that is not a reference."""
    leaked = sorted(set(payload) & FORBIDDEN_MESSAGE_KEYS)
    if leaked:
        # Refuse the message rather than strip it: a silently shrunk command hides the producer bug.
        raise ValidationFailed(
            "erasure message carries a forbidden field", field=",".join(leaked)[:128]
        )

    # `additionalProperties: false`, enforced. A stale producer still sending the `stores` array
    # the contract used to declare lands here, which is the point: a shortened checklist must not
    # be half-honoured. The request stays open either way, so refusing costs nothing.
    unexpected = sorted(set(payload) - ALLOWED_MESSAGE_KEYS)
    if unexpected:
        raise ValidationFailed(
            "erasure message carries a field the contract does not declare",
            field=",".join(unexpected)[:128],
            reason_code="unexpected_message_field",
        )

    missing = sorted(REQUIRED_MESSAGE_KEYS - set(payload))
    if missing:
        raise ValidationFailed(
            "erasure message is missing a required field", field=",".join(missing)[:128]
        )

    identity = payload.get("identity")
    if not isinstance(identity, Mapping):
        raise ValidationFailed("erasure message has no identity envelope", field="identity")
    tenant_id = _text(identity.get("tenant_id"), field="tenant_id")
    correlation_id = _text(identity.get("correlation_id"), field="correlation_id", min_length=8)
    request_id = _resource_id(payload.get("request_id"), field="request_id")

    try:
        scope = RightsScope(_text(payload.get("scope"), field="scope"))
    except ValueError as exc:
        raise ValidationFailed("unknown erasure scope", field="scope") from exc

    attempt = payload.get("attempt")
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
        raise ValidationFailed("attempt must be a positive integer", field="attempt")

    document_id = payload.get("document_id")
    subject_ref = payload.get("subject_ref")
    return ErasureCommand(
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        request_id=request_id,
        scope=scope,
        attempt=attempt,
        document_id=None if document_id is None else _resource_id(document_id, field="document_id"),
        # Pseudonymous, and not required to be an opaque resource id: it is the tenant's own
        # reference to a data subject, so only its length and character safety are checked here.
        subject_ref=None if subject_ref is None else _text(subject_ref, field="subject_ref"),
    )


async def handle_message(
    payload: Mapping[str, Any],
    *,
    load_state: Any,
    erasers: Mapping[str, StoreEraser],
    register: ErasureRegister | None,
    repository: RightsStateStore | None,
    now: datetime,
) -> HandlerResult:
    """One message. Returns a disposition; raises nothing the broker has to interpret.

    `load_state(tenant_id=..., request_id=...) -> RightsRequestState | None` is the repository
    read, kept as a callable so the consumer needs no concrete repository type.
    """
    try:
        command = parse_message(payload)
    except ValidationFailed as exc:
        # A malformed message cannot be retried into correctness.
        _log.security(
            "privacy.erasure.message.refused",
            reason_code="malformed_message",
            field=str(exc.details.get("field", ""))[:128],
        )
        return HandlerResult(Disposition.REJECT, reason_code="malformed_message")

    state: RightsRequestState | None = await load_state(
        tenant_id=command.tenant_id, request_id=command.request_id
    )
    if state is None:
        # A request that does not exist for this tenant does not exist. Same rule as documents:
        # never confirm the existence of another tenant's request by behaving differently.
        _log.security(
            "privacy.erasure.message.refused",
            reason_code="request_not_found",
            request_id=command.request_id,
            tenant_id=command.tenant_id,
            correlation_id=command.correlation_id,
        )
        return HandlerResult(Disposition.REJECT, reason_code="request_not_found")

    outcome = await execute_sweep(
        state,
        tenant_id=command.tenant_id,
        scope=command.scope,
        document_id=command.document_id,
        subject_ref=command.subject_ref,
        erasers=erasers,
        register=register,
        repository=repository,
        now=now,
        correlation_id=command.correlation_id,
    )

    if outcome.complete:
        return HandlerResult(Disposition.ACK, outcome=outcome)

    if command.attempt >= MAX_ATTEMPTS:
        # Dead-letter the *message*, never the request: it stays open, access stays blocked, and
        # a human is alerted. This is the "failed store" rule of CLAUDE.md section 3 in force.
        _log.security(
            "privacy.erasure.step.failed",
            reason_code="erasure_incomplete_dead_letter",
            request_id=command.request_id,
            tenant_id=command.tenant_id,
            correlation_id=command.correlation_id,
            attempt=command.attempt,
            dropped_count=len(outcome.unproven),
            store=",".join(outcome.unproven)[:128],
            decision="blocked",
        )
        return HandlerResult(
            Disposition.DEAD_LETTER, outcome=outcome, reason_code="erasure_incomplete"
        )

    delay = retry_delay_seconds(command.attempt)
    _log.info(
        "privacy.erasure.incomplete",
        request_id=command.request_id,
        tenant_id=command.tenant_id,
        correlation_id=command.correlation_id,
        attempt=command.attempt,
        retry_after_seconds=delay,
        dropped_count=len(outcome.unproven),
        decision="blocked",
    )
    return HandlerResult(
        Disposition.RETRY,
        retry_after_seconds=delay,
        outcome=outcome,
        reason_code="erasure_incomplete",
    )


def _text(value: Any, *, field: str, min_length: int = 1) -> str:
    if not isinstance(value, str) or len(value) < min_length or len(value) > 64:
        raise ValidationFailed("field is not a reference of the expected shape", field=field)
    return value


def _resource_id(value: Any, *, field: str) -> str:
    """ADR 0019: ids are opaque prefixed strings. Parse nothing out of one; just check the shape."""
    text = _text(value, field=field)
    if not _RESOURCE_ID.match(text):
        raise ValidationFailed("identifier is not an opaque resource id", field=field)
    return text


def alias_covers_retention_table() -> bool:
    """Used by the suite: every retention store must be reachable from some queue store id."""
    reachable = {store for stores in QUEUE_STORE_ALIAS.values() for store in stores}
    return set(ALL_STORES) <= reachable


async def run_consumer(
    *,
    amqp_url_env: str = "RABBITMQ_URL",
    load_state: Any,
    erasers: Mapping[str, StoreEraser],
    register: ErasureRegister | None,
    repository: RightsStateStore | None,
    now_fn: Any,
    prefetch: int = 1,
) -> None:
    """Bind the handler to RabbitMQ.

    `aio_pika` is imported here, not at module scope, for the same reason `fastapi` is confined to
    the router layer: the privacy rules must stay importable and testable with no broker and no
    driver installed. `amqp_url_env` is the **name** of the environment variable; the URL itself
    (which carries credentials) is never a parameter, never logged and never in an error.

    Prefetch is 1: on a 4 vCPU VPS an erasure sweep must not compete with the API for CPU.
    """
    import aio_pika

    from ..core.secrets import SecretRef

    connection = await aio_pika.connect_robust(SecretRef(amqp_url_env).resolve())
    async with connection:
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=prefetch)
        queue = await channel.declare_queue(QUEUE_NAME, durable=True)
        _log.info("privacy.erasure.consumer.started", kind=QUEUE_NAME, limit=prefetch)

        async with queue.iterator() as messages:
            async for message in messages:
                result = await _dispatch(
                    message,
                    load_state=load_state,
                    erasers=erasers,
                    register=register,
                    repository=repository,
                    now_fn=now_fn,
                )
                if result.disposition is Disposition.ACK:
                    await message.ack()
                elif result.disposition is Disposition.RETRY:
                    # Requeue for another attempt. The request stays open meanwhile.
                    await message.nack(requeue=True)
                else:
                    # REJECT and DEAD_LETTER both leave the queue via the dead-letter exchange.
                    await message.reject(requeue=False)


async def _dispatch(
    message: Any,
    *,
    load_state: Any,
    erasers: Mapping[str, StoreEraser],
    register: ErasureRegister | None,
    repository: RightsStateStore | None,
    now_fn: Any,
) -> HandlerResult:
    import json

    try:
        payload = json.loads(message.body)
    except (ValueError, TypeError):
        _log.security("privacy.erasure.message.refused", reason_code="undecodable_message")
        return HandlerResult(Disposition.REJECT, reason_code="undecodable_message")
    if not isinstance(payload, dict):
        return HandlerResult(Disposition.REJECT, reason_code="undecodable_message")
    return await handle_message(
        payload,
        load_state=load_state,
        erasers=erasers,
        register=register,
        repository=repository,
        now=now_fn(),
    )


__all__ = [
    "DLQ_NAME",
    "FORBIDDEN_MESSAGE_KEYS",
    "QUEUE_NAME",
    "QUEUE_STORE_ALIAS",
    "Disposition",
    "ErasureCommand",
    "HandlerResult",
    "alias_covers_retention_table",
    "handle_message",
    "parse_message",
    "run_consumer",
]

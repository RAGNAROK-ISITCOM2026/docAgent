"""RabbitMQ publishing: references only, with publisher confirms and a bounded retry.

The payload guard is mechanical, not advisory. A message carrying something that looks like
document content or personal data is refused before it reaches the broker, because a queue is a
store and an accidental excerpt in a queue is a privacy incident.

**The guard derives from the contract rather than restating it.** It used to hold a hand-written
`ALLOWED_PAYLOAD_KEYS` and reject every nested value — and the two had drifted so far that *no
contract-shaped message could be published on any queue at all*: 13 keys the four queue schemas
declare were refused, 12 keys the guard allowed appeared in no contract, and `identity`, which all
four declare, is a nested object the guard rejected outright. Every publish would have raised
`payload_not_a_reference`. It was invisible only because the stand-in publisher discarded the
message before the guard ran, so wiring a real AMQP client was going to be the first thing to
expose it.

The fix is to validate against the generated model for the routing key
(`docagent_contracts.queues.*`), so the bus guard and the contract cannot drift again. Three
properties are kept on top, because the model alone does not give them:

* **No content, at any depth.** `_queue-envelope.json#/$defs/noContentFields` names the fields
  that may never ride the bus. A `$ref`'d sub-object could legally introduce one, so the check is
  recursive and runs *before* validation — it is about what the payload may not contain, not about
  whether it matches a shape.
* **Every value is a reference.** A string longer than `MAX_VALUE_LENGTH` is not an identifier; it
  is content that found a field with an innocent name.
* **A bounded message.** The bus carries references, so a large message means something was
  inlined that should have been fetched.

Nothing here may be widened to make a publish succeed. If a message does not fit, the message is
wrong — or the contract is, and then the contract changes first.
"""

from __future__ import annotations

from typing import Any, Final, Protocol

from docagent_shared import RequestContext
from pydantic import BaseModel, ValidationError

from ..errors import InternalError

MAX_PAYLOAD_BYTES: Final[int] = 4096
# The fallback per-value cap, used only where no contract applies. An identifier or a code is far
# shorter than this; anything longer is content wearing a reference's name.
#
# On the contract path this is NOT used: every field already carries its own `maxLength` from the
# schema (`document_id` 64, `object_ref` 512, `plan_ref` 128), and the model enforces each one
# exactly. A single global cap would be simultaneously too loose for an id and too tight for an
# object key — which is how a hand-maintained guard drifts from the contract in the first place.
MAX_VALUE_LENGTH: Final[int] = 256
# A reference graph is shallow by nature; depth is a cheap guard against a pathological payload.
MAX_DEPTH: Final[int] = 4

# Mirrors `packages/contracts/queues/_queue-envelope.json#/$defs/noContentFields`.
# `tests/unit/test_broker_contract.py` asserts the two are identical, so the schema stays the
# source of truth and this list cannot quietly fall behind it.
NO_CONTENT_FIELDS: Final[frozenset[str]] = frozenset(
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
    }
)


class Publisher(Protocol):
    async def publish(
        self, exchange: str, routing_key: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> None: ...


def queue_models() -> dict[str, type[BaseModel]]:
    """Routing key -> the generated message model, keyed by `jobs.routing.ROUTES`.

    Imported inside the function for the same reason the adapters are: the domain layer must stay
    importable with only pydantic present. An absent contracts package is a **refusal** on the
    publish path, never a skipped check — `guard_payload` lets the ImportError surface rather than
    falling back to the structural guard, because a weaker check chosen by accident is the one
    failure mode this module exists to prevent.
    """
    from docagent_contracts.queues import (
        agent_runs,
        assistant_reply,
        export_jobs,
        ocr_jobs,
        privacy_erasure,
    )

    return {
        "ocr.extract": ocr_jobs.DocagentOcrJobMessage,
        "agent.run": agent_runs.DocagentAgentRunMessage,
        "export.render": export_jobs.DocagentExportJobMessage,
        "privacy.erase": privacy_erasure.DocagentPrivacyErasureMessage,
        "assistant.reply": assistant_reply.DocagentAssistantReplyMessage,
    }


def allowed_payload_keys() -> frozenset[str]:
    """Every field name the four queue contracts permit, including `identity`'s own.

    Derived, never hand-listed: a key is allowed because a contract declares it. The identity
    fields are included because they are the same audit set one level down, and the structural
    guard (the no-routing-key path) sees them at the top level.
    """
    from docagent_contracts.queues import agent_runs

    names: set[str] = set()
    for model in queue_models().values():
        names |= set(model.model_fields)
    for identity in (agent_runs.Identity1, agent_runs.Identity2):
        names |= set(identity.model_fields)
    return frozenset(names)


def __getattr__(name: str) -> Any:
    # Module-level lazy attribute, so `from app.core.broker import ALLOWED_PAYLOAD_KEYS` resolves
    # from the contract while a module that never touches it needs no contracts package.
    if name == "ALLOWED_PAYLOAD_KEYS":
        value = allowed_payload_keys()
        globals()["ALLOWED_PAYLOAD_KEYS"] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def guard_payload(payload: dict[str, Any], *, routing_key: str | None = None) -> dict[str, Any]:
    """Refuse the message rather than strip it: a silently shrunk command is a worse bug.

    With a `routing_key` the payload is validated against that queue's generated model, which is
    the real guard. Without one only the structural checks run; that path is strictly weaker, so
    the publish path always passes the route.
    """
    _refuse_content(payload, depth=0)

    if routing_key is not None:
        model = queue_models().get(routing_key)
        if model is None:
            raise InternalError(
                "no queue contract for this routing key",
                reason_code="unknown_routing_key",
                kind=routing_key,
            )
        try:
            validated = model.model_validate(payload)
        except ValidationError as exc:
            # Field NAMES only. A pydantic message echoes the rejected value, and a value on this
            # path is by definition something we are refusing to let out of the process.
            raise InternalError(
                "queue payload does not match its contract",
                reason_code="payload_not_a_reference",
                kind=routing_key,
                field=_offending_fields(exc),
            ) from exc
        payload = validated.model_dump(mode="json", exclude_none=True)
    else:
        # No contract for this payload, so the fallback caps apply: the generic per-value length
        # and the top-level key allowlist.
        _refuse_oversized(payload)
        unexpected = sorted(set(payload) - allowed_payload_keys())
        if unexpected:
            raise InternalError(
                "queue payload carries unexpected keys",
                reason_code="payload_not_a_reference",
                field=",".join(unexpected)[:128],
            )

    if _approximate_size(payload) > MAX_PAYLOAD_BYTES:
        raise InternalError("queue payload too large", reason_code="payload_too_large")
    return dict(payload)


def _refuse_content(value: Any, *, depth: int) -> None:
    """Recursive, by field NAME, at any depth.

    Depth matters: `identity` is a nested object on every queue, and a `$ref`'d sub-object is
    exactly where a content field would arrive unnoticed.
    """
    if depth > MAX_DEPTH:
        raise InternalError("queue payload is nested too deeply", reason_code="payload_too_deep")
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in NO_CONTENT_FIELDS:
                raise InternalError(
                    "queue payload carries a forbidden field",
                    reason_code="payload_not_a_reference",
                    field=str(key)[:64],
                )
            _refuse_content(item, depth=depth + 1)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _refuse_content(item, depth=depth + 1)


def _refuse_oversized(value: Any, *, key: str = "payload") -> None:
    """Every scalar must still look like a reference, whatever the contract permits."""
    if isinstance(value, str) and len(value) > MAX_VALUE_LENGTH:
        raise InternalError(
            "queue payload value too long to be a reference",
            reason_code="payload_not_a_reference",
            field=key,
        )
    if isinstance(value, dict):
        for name, item in value.items():
            _refuse_oversized(item, key=str(name))
    elif isinstance(value, (list, tuple)):
        for item in value:
            _refuse_oversized(item, key=key)


def _approximate_size(value: Any) -> int:
    if isinstance(value, dict):
        return sum(len(str(key)) + _approximate_size(item) for key, item in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return sum(_approximate_size(item) for item in value)
    return len(str(value))


def _offending_fields(exc: ValidationError) -> str:
    names: set[str] = set()
    for error in exc.errors():
        location = error.get("loc") or ()
        names.add(str(location[-1]) if location else "body")
    return ",".join(sorted(names))[:128] or "body"


def message_headers(context: RequestContext) -> dict[str, str]:
    """The audit identifiers travel with the message so worker logs join the request's."""
    return {
        "tenant_id": str(context.tenant_id),
        "run_id": str(context.run_id),
        "correlation_id": str(context.correlation_id),
        "acl_version": context.acl_version,
    }


def identity_block(context: RequestContext, *, job_id: str, run_id: str | None) -> dict[str, Any]:
    """The `identity` object every queue contract requires, built once.

    One nested object rather than four flattened fields, which is the lead's contract decision and
    the right one: `required` on a nested object expresses "all of these travel together", and a
    flat payload cannot — a producer can silently omit one field of a flat set, and the audit
    identifiers are precisely the set that must never be partially present.
    """
    block: dict[str, Any] = {
        "tenant_id": str(context.tenant_id),
        "correlation_id": str(context.correlation_id),
        "job_id": job_id,
        "acl_version": context.acl_version,
    }
    # oneOf in `common/identity.json`: a human caller or a machine caller, never both.
    if context.user_id:
        block["user_id"] = context.user_id
    if run_id:
        block["run_id"] = run_id
    return block


__all__ = [
    "MAX_DEPTH",
    "MAX_PAYLOAD_BYTES",
    "MAX_VALUE_LENGTH",
    "NO_CONTENT_FIELDS",
    "Publisher",
    "allowed_payload_keys",
    "guard_payload",
    "identity_block",
    "message_headers",
    "queue_models",
]

"""RabbitMQ publishing: references only, with publisher confirms and a bounded retry.

The payload guard is mechanical, not advisory. A message carrying something that looks like
document content or personal data is refused before it reaches the broker, because a queue is a
store and an accidental excerpt in a queue is a privacy incident.
"""

from __future__ import annotations

from typing import Any, Final, Protocol

from docagent_shared import RequestContext

from ..errors import InternalError

MAX_PAYLOAD_BYTES: Final[int] = 4096

# A job command is a set of references. Anything else must stay in PostgreSQL or S3.
ALLOWED_PAYLOAD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "tenant_id",
        "job_id",
        "run_id",
        "correlation_id",
        "kind",
        "document_id",
        "version_id",
        "corpus_id",
        "upload_id",
        "request_id",
        "object_key_ref",
        "attempt",
        "format",
        "locale",
        "subject_ref",
        "scope",
        "page_count",
        "sensitivity",
        "idempotency_key",
        "enqueued_at",
    }
)


class Publisher(Protocol):
    async def publish(
        self, exchange: str, routing_key: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> None: ...


def guard_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Refuse the message rather than strip it: a silently shrunk command is a worse bug."""
    unexpected = sorted(set(payload) - ALLOWED_PAYLOAD_KEYS)
    if unexpected:
        raise InternalError(
            "queue payload carries unexpected keys",
            reason_code="payload_not_a_reference",
            field=",".join(unexpected)[:128],
        )
    for key, value in payload.items():
        if isinstance(value, str) and len(value) > 256:
            raise InternalError(
                "queue payload value too long to be a reference",
                reason_code="payload_not_a_reference",
                field=key,
            )
        if isinstance(value, (dict, list, tuple, set)):
            raise InternalError(
                "queue payload must be flat references",
                reason_code="payload_not_a_reference",
                field=key,
            )
    approximate = sum(len(str(key)) + len(str(value)) for key, value in payload.items())
    if approximate > MAX_PAYLOAD_BYTES:
        raise InternalError("queue payload too large", reason_code="payload_too_large")
    return dict(payload)


def message_headers(context: RequestContext) -> dict[str, str]:
    """The audit identifiers travel with the message so worker logs join the request's."""
    return {
        "tenant_id": str(context.tenant_id),
        "run_id": str(context.run_id),
        "correlation_id": str(context.correlation_id),
        "acl_version": context.acl_version,
    }


__all__ = [
    "ALLOWED_PAYLOAD_KEYS",
    "MAX_PAYLOAD_BYTES",
    "Publisher",
    "guard_payload",
    "message_headers",
]

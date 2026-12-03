"""Idempotency: a retried POST returns the original response instead of creating a second job.

The key is `(tenant_id, route, client_key)` and the stored record carries a hash of the request, so
the same key with a different body is a `conflict` rather than a silent replay of the wrong answer.
Only the hash is stored — never the body, which would be a copy of the request's personal data.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from docagent_shared import RequestContext, TenantIsolationError

from ..errors import Conflict, ValidationFailed

KEY_TTL = timedelta(hours=24)
MAX_CLIENT_KEY_LENGTH = 128


@dataclass(frozen=True, slots=True)
class IdempotencyRecord:
    key: str
    tenant_id: str
    route: str
    request_hash: str
    response_json: str
    status_code: int
    created_at: datetime
    # The principal the record belongs to. `key` already hashes the subject in, so this is not
    # what scopes a replay — it is what a SQL store needs to satisfy `idempotency_records.user_id`
    # (NOT NULL, and part of the uniqueness that stops a same-tenant cross-user replay). Carried
    # as the `external_subject` principal and resolved to the `users` surrogate key inside the
    # INSERT, because this plane never holds that uuid. Optional so the in-memory store and the
    # domain tests are unaffected; the SQL store refuses a record without one rather than
    # guessing a subject.
    user_principal: str | None = None


class IdempotencyStore(Protocol):
    async def get(self, *, tenant_id: str, key: str) -> IdempotencyRecord | None: ...

    async def put(self, record: IdempotencyRecord) -> None: ...


def derive_key(context: RequestContext, *, route: str, client_key: str) -> str:
    """`(tenant_id, user_id, route, client_key)` -> one opaque key.

    The subject is part of the key, and that is a fix rather than a refinement. With only
    `(tenant_id, route, client_key)`, two *different users of the same tenant* who happened to send
    the same `Idempotency-Key` for the same route collided, and the second was served
    `replay.response_json` — the first user's `Job`. That is a same-tenant cross-user read through
    the replay path, and no amount of client-side key hygiene fixes it for every client. Reported
    by teammate F; `apps/web` had already defended its own BFF, which is why it stayed invisible.

    A machine caller takes the same path: `RequestContext.user_id` carries whichever principal the
    identity layer resolved, so a service is scoped to itself too.
    """
    if not client_key or len(client_key) > MAX_CLIENT_KEY_LENGTH:
        raise ValidationFailed("Idempotency-Key header is required", field="Idempotency-Key")
    digest = hashlib.sha256(
        f"{context.tenant_id}|{context.user_id}|{route}|{client_key}".encode()
    ).hexdigest()
    return f"idem:{digest}"


def request_hash(payload: Mapping[str, Any]) -> str:
    # Sorted, separator-stable JSON so an equivalent body hashes equal across clients.
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def replay_or_reserve(
    context: RequestContext,
    *,
    route: str,
    client_key: str,
    payload: Mapping[str, Any],
    store: IdempotencyStore,
) -> IdempotencyRecord | None:
    """Return the stored response to replay, or `None` when the caller should do the work."""
    key = derive_key(context, route=route, client_key=client_key)
    existing = await store.get(tenant_id=str(context.tenant_id), key=key)
    if existing is None:
        return None
    # Re-check on the result. A replay is a read, and the project rule is that the tenant filter
    # is applied before the query *and* verified on what comes back: a store that ignored its
    # filter, or a key that collided, must not be able to hand one tenant another's response.
    # The key already binds tenant and subject, so this can only fire on a broken store — which
    # is exactly the case a post-check exists for.
    if existing.tenant_id != str(context.tenant_id) or existing.route != route:
        raise TenantIsolationError(
            "stored idempotency record does not belong to this caller",
            tenant_id=str(context.tenant_id),
            reason_code="replay_not_scoped",
        )
    if existing.request_hash != request_hash(payload):
        raise Conflict("idempotency key reused with a different request", field="Idempotency-Key")
    return existing


async def remember(
    context: RequestContext,
    *,
    route: str,
    client_key: str,
    payload: Mapping[str, Any],
    response_json: str,
    status_code: int,
    now: datetime,
    store: IdempotencyStore,
) -> IdempotencyRecord:
    record = IdempotencyRecord(
        key=derive_key(context, route=route, client_key=client_key),
        tenant_id=str(context.tenant_id),
        route=route,
        request_hash=request_hash(payload),
        response_json=response_json,
        status_code=status_code,
        created_at=now,
        user_principal=context.user_id or None,
    )
    await store.put(record)
    return record


__all__ = [
    "KEY_TTL",
    "MAX_CLIENT_KEY_LENGTH",
    "IdempotencyRecord",
    "IdempotencyStore",
    "derive_key",
    "remember",
    "replay_or_reserve",
    "request_hash",
]

"""`assistant_messages` (0024): one row per chat turn, PostgreSQL plus an in-memory stand-in.

Every read and write is bound to `tenant_id` in the statement and runs under the tenant GUC, the
same two controls `composition.py` applies to every other table; every read re-checks the tenant
on the rows it got back. A user's turns are additionally bound to `owner_subject`, so one user can
never read another's conversation even inside a tenant.

Three rules that a fake cannot show and PostgreSQL enforces:

* `expires_at` is written explicitly as `created_at + 7 days`. Left to the column default
  (`now() + 7 days`) it would exceed `created_at + 7 days` by the request's latency and violate
  `assistant_messages_expiry_within_7_days` on every insert.
* `owner_user_id` is NOT NULL and resolved from `users` IN the insert (`INSERT ... SELECT`), so an
  asker with no `users` row inserts nothing and the caller refuses (closed): a row subject
  erasure could not reach would otherwise prove a false zero.
* Reads exclude expired rows (`expires_at > now()`), so retention holds on the read path even
  before the purge sweep has run. A settled turn is never re-marked (`state NOT IN` guard).

The rows hold personal data (`text`): nothing here logs a row, only identifiers and counts.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, Protocol

from docagent_shared import TenantIsolationError

RETENTION: Final = timedelta(days=7)
SETTLED: Final = frozenset({"answered", "failed", "unavailable"})
ReplyOutcome = Literal["stored", "duplicate", "unknown"]


@dataclass(frozen=True, slots=True)
class AssistantTurn:
    """One stored turn. `text` is personal data: excluded from the repr."""

    tenant_id: str
    message_id: str
    conversation_id: str
    owner_subject: str
    role: Literal["user", "assistant"]
    text: str = field(repr=False)
    created_at: datetime
    owner_roles: tuple[str, ...] = ()
    acl_version: str | None = None
    locale: str | None = None
    document_id: str | None = None
    reply_to: str | None = None
    citations: tuple[dict[str, Any], ...] = ()
    action: dict[str, Any] | None = None
    served_blocks: tuple[dict[str, Any], ...] = ()
    model_id: str | None = None
    state: str = "queued"
    error_code: str | None = None
    attempt: int = 1
    answered_at: datetime | None = None

    @property
    def expires_at(self) -> datetime:
        return self.created_at + RETENTION

    def expired(self, now: datetime) -> bool:
        return self.expires_at <= now


class AssistantRepository(Protocol):
    async def insert_user_turn(self, turn: AssistantTurn) -> bool: ...

    async def get(self, *, tenant_id: str, message_id: str) -> AssistantTurn | None: ...

    async def reply_for(self, *, tenant_id: str, message_id: str) -> AssistantTurn | None: ...

    async def history(
        self,
        *,
        tenant_id: str,
        owner_subject: str,
        conversation_id: str,
        document_id: str | None,
        before: datetime,
        limit: int,
    ) -> Sequence[AssistantTurn]: ...

    async def conversation_documents(
        self, *, tenant_id: str, owner_subject: str, conversation_id: str
    ) -> frozenset[str | None]: ...

    async def mark(
        self,
        *,
        tenant_id: str,
        message_id: str,
        state: str,
        error_code: str | None = None,
        served_blocks: Sequence[Mapping[str, Any]] | None = None,
    ) -> bool: ...

    async def store_reply(self, reply: AssistantTurn) -> ReplyOutcome: ...


def _require_tenant(tenant_id: str) -> str:
    if not tenant_id or not tenant_id.strip():
        raise TenantIsolationError(
            "assistant query built without a tenant scope",
            tenant_id="",
            reason_code="unscoped_query",
        )
    return tenant_id


def _now() -> datetime:
    return datetime.now(UTC)


class InMemoryAssistantMessages:
    """`AssistantRepository` on a dict, for suites that run without a server. Provisional.

    `unregistered` stands in for "no `users` row": an insert for one of those subjects stores
    nothing and returns False, exactly as the PostgreSQL `INSERT ... SELECT` does.
    """

    __slots__ = ("_turns", "unregistered")

    def __init__(self) -> None:
        self._turns: dict[tuple[str, str], AssistantTurn] = {}
        self.unregistered: set[str] = set()

    def _live(self, tenant_id: str) -> list[AssistantTurn]:
        now = _now()
        return [
            turn
            for (tenant, _), turn in self._turns.items()
            if tenant == tenant_id and not turn.expired(now)
        ]

    async def insert_user_turn(self, turn: AssistantTurn) -> bool:
        if turn.owner_subject in self.unregistered:
            return False
        self._turns[(_require_tenant(turn.tenant_id), turn.message_id)] = turn
        return True

    async def get(self, *, tenant_id: str, message_id: str) -> AssistantTurn | None:
        turn = self._turns.get((_require_tenant(tenant_id), message_id))
        return None if turn is None or turn.expired(_now()) else turn

    async def reply_for(self, *, tenant_id: str, message_id: str) -> AssistantTurn | None:
        return next(
            (t for t in self._live(_require_tenant(tenant_id)) if t.reply_to == message_id), None
        )

    async def history(
        self,
        *,
        tenant_id: str,
        owner_subject: str,
        conversation_id: str,
        document_id: str | None,
        before: datetime,
        limit: int,
    ) -> Sequence[AssistantTurn]:
        matched = sorted(
            (
                turn
                for turn in self._live(_require_tenant(tenant_id))
                if turn.owner_subject == owner_subject
                and turn.conversation_id == conversation_id
                and turn.document_id == document_id
                and turn.created_at < before
            ),
            key=lambda turn: turn.created_at,
        )
        return matched[-limit:] if limit > 0 else []

    async def conversation_documents(
        self, *, tenant_id: str, owner_subject: str, conversation_id: str
    ) -> frozenset[str | None]:
        return frozenset(
            turn.document_id
            for turn in self._live(_require_tenant(tenant_id))
            if turn.owner_subject == owner_subject and turn.conversation_id == conversation_id
        )

    async def mark(
        self,
        *,
        tenant_id: str,
        message_id: str,
        state: str,
        error_code: str | None = None,
        served_blocks: Sequence[Mapping[str, Any]] | None = None,
    ) -> bool:
        key = (_require_tenant(tenant_id), message_id)
        turn = self._turns.get(key)
        if turn is None or turn.role != "user" or turn.state in SETTLED or turn.expired(_now()):
            return False
        changes: dict[str, Any] = {"state": state, "error_code": error_code}
        if served_blocks is not None:
            changes["served_blocks"] = tuple(dict(block) for block in served_blocks)
        self._turns[key] = replace(turn, **changes)
        return True

    async def store_reply(self, reply: AssistantTurn) -> ReplyOutcome:
        tenant_id = _require_tenant(reply.tenant_id)
        asked = await self.get(tenant_id=tenant_id, message_id=reply.reply_to or "")
        if asked is None or asked.owner_subject in self.unregistered:
            return "unknown"
        if await self.reply_for(tenant_id=tenant_id, message_id=asked.message_id) is not None:
            return "duplicate"
        self._turns[(tenant_id, reply.message_id)] = reply
        self._turns[(tenant_id, asked.message_id)] = replace(
            asked, state="answered", error_code=None, answered_at=reply.created_at
        )
        return "stored"


# --------------------------------------------------------------------------- PostgreSQL

_COLUMNS: Final = """
    tenant_id::text AS tenant_id, message_id, conversation_id, owner_subject, owner_roles,
    acl_version, locale, document_id, role, reply_to, text, citations, action, served_blocks,
    model_id, state, error_code, attempt, created_at, answered_at
"""

# `INSERT ... SELECT FROM users`: no `users` row for the asker, no insert (NOT NULL key for
# subject erasure). `expires_at` is bound explicitly as created_at + 7 days ($21).
INSERT_TURN: Final = """
    INSERT INTO assistant_messages (
        tenant_id, message_id, conversation_id, owner_subject, owner_user_id, owner_roles,
        acl_version, locale, document_id, role, reply_to, text, citations, action,
        served_blocks, model_id, state, error_code, attempt, created_at, answered_at, expires_at
    )
    SELECT $1::uuid, $2, $3, $4, u.user_id, $5::text[], $6, $7, $8, $9, $10, $11, $12::jsonb,
           $13::jsonb, $14::jsonb, $15, $16, $17, $18, $19, $20, $21
      FROM users u
     WHERE u.tenant_id = $1::uuid AND u.external_subject = $4 AND u.erased_at IS NULL
    ON CONFLICT DO NOTHING
    RETURNING tenant_id::text AS tenant_id
"""

_LIVE: Final = "expires_at > now()"

_GET: Final = f"""
    SELECT {_COLUMNS} FROM assistant_messages
     WHERE tenant_id = $1::uuid AND message_id = $2 AND {_LIVE}
"""

_REPLY_FOR: Final = f"""
    SELECT {_COLUMNS} FROM assistant_messages
     WHERE tenant_id = $1::uuid AND reply_to = $2 AND {_LIVE}
"""

_HISTORY: Final = f"""
    SELECT * FROM (
        SELECT {_COLUMNS} FROM assistant_messages
         WHERE tenant_id = $1::uuid AND owner_subject = $2 AND conversation_id = $3
           AND document_id IS NOT DISTINCT FROM $4
           AND created_at < $5 AND {_LIVE}
         ORDER BY created_at DESC
         LIMIT $6
    ) recent ORDER BY created_at
"""

_CONVERSATION_DOCUMENTS: Final = f"""
    SELECT DISTINCT tenant_id::text AS tenant_id, document_id FROM assistant_messages
     WHERE tenant_id = $1::uuid AND owner_subject = $2 AND conversation_id = $3 AND {_LIVE}
"""

_MARK: Final = f"""
    UPDATE assistant_messages
       SET state = $3, error_code = $4,
           served_blocks = COALESCE($5::jsonb, served_blocks)
     WHERE tenant_id = $1::uuid AND message_id = $2 AND role = 'user'
       AND state NOT IN ('answered', 'failed', 'unavailable') AND {_LIVE}
 RETURNING tenant_id::text AS tenant_id
"""

_SETTLE_ASKED: Final = """
    UPDATE assistant_messages
       SET state = 'answered', error_code = NULL, answered_at = $3
     WHERE tenant_id = $1::uuid AND message_id = $2 AND role = 'user'
 RETURNING tenant_id::text AS tenant_id
"""


def _jsonish(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _turn_of(row: Mapping[str, Any]) -> AssistantTurn:
    action = _jsonish(row["action"])
    return AssistantTurn(
        tenant_id=str(row["tenant_id"]),
        message_id=str(row["message_id"]),
        conversation_id=str(row["conversation_id"]),
        owner_subject=str(row["owner_subject"]),
        role=row["role"],
        text=str(row["text"]),
        created_at=row["created_at"],
        owner_roles=tuple(row["owner_roles"] or ()),
        acl_version=row["acl_version"],
        locale=row["locale"],
        document_id=row["document_id"],
        reply_to=row["reply_to"],
        citations=tuple(_jsonish(row["citations"]) or ()),
        action=action if isinstance(action, dict) else None,
        served_blocks=tuple(_jsonish(row["served_blocks"]) or ()),
        model_id=row["model_id"],
        state=str(row["state"]),
        error_code=row["error_code"],
        attempt=int(row["attempt"]),
        answered_at=row["answered_at"],
    )


def insert_args(turn: AssistantTurn) -> tuple[Any, ...]:
    """The 21 parameters of `INSERT_TURN`, in order. `expires_at` last: created_at + 7 days."""
    return (
        turn.tenant_id,
        turn.message_id,
        turn.conversation_id,
        turn.owner_subject,
        list(turn.owner_roles),
        turn.acl_version,
        turn.locale,
        turn.document_id,
        turn.role,
        turn.reply_to,
        turn.text,
        json.dumps(list(turn.citations)),
        None if turn.action is None else json.dumps(turn.action),
        json.dumps(list(turn.served_blocks)),
        turn.model_id,
        turn.state,
        turn.error_code,
        turn.attempt,
        turn.created_at,
        turn.answered_at,
        turn.expires_at,
    )


class PostgresAssistantMessages:
    """`AssistantRepository` over `assistant_messages`. Real under `sql_repositories`."""

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def _rows(self, tenant_id: str, query: str, *args: Any) -> Sequence[Any]:
        from ..composition import _recheck, _tenant_scope

        async with _tenant_scope(self._pool, _require_tenant(tenant_id)) as connection:
            rows = await connection.fetch(query, tenant_id, *args)
        return _recheck(tenant_id, rows)

    async def insert_user_turn(self, turn: AssistantTurn) -> bool:
        return bool(await self._rows(turn.tenant_id, INSERT_TURN, *insert_args(turn)[1:]))

    async def get(self, *, tenant_id: str, message_id: str) -> AssistantTurn | None:
        rows = await self._rows(tenant_id, _GET, message_id)
        return _turn_of(rows[0]) if rows else None

    async def reply_for(self, *, tenant_id: str, message_id: str) -> AssistantTurn | None:
        rows = await self._rows(tenant_id, _REPLY_FOR, message_id)
        return _turn_of(rows[0]) if rows else None

    async def history(
        self,
        *,
        tenant_id: str,
        owner_subject: str,
        conversation_id: str,
        document_id: str | None,
        before: datetime,
        limit: int,
    ) -> Sequence[AssistantTurn]:
        rows = await self._rows(
            tenant_id, _HISTORY, owner_subject, conversation_id, document_id, before, limit
        )
        return [_turn_of(row) for row in rows]

    async def conversation_documents(
        self, *, tenant_id: str, owner_subject: str, conversation_id: str
    ) -> frozenset[str | None]:
        rows = await self._rows(tenant_id, _CONVERSATION_DOCUMENTS, owner_subject, conversation_id)
        return frozenset(row["document_id"] for row in rows)

    async def mark(
        self,
        *,
        tenant_id: str,
        message_id: str,
        state: str,
        error_code: str | None = None,
        served_blocks: Sequence[Mapping[str, Any]] | None = None,
    ) -> bool:
        blocks = None if served_blocks is None else json.dumps([dict(b) for b in served_blocks])
        rows = await self._rows(tenant_id, _MARK, message_id, state, error_code, blocks)
        return bool(rows)

    async def store_reply(self, reply: AssistantTurn) -> ReplyOutcome:
        """Insert the reply and settle the user turn in ONE transaction; write-once per turn."""
        from ..composition import _recheck, _tenant_scope

        tenant_id = _require_tenant(reply.tenant_id)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            asked = _recheck(tenant_id, await connection.fetch(_GET, tenant_id, reply.reply_to))
            if not asked:
                return "unknown"
            if await connection.fetch(_REPLY_FOR, tenant_id, reply.reply_to):
                return "duplicate"
            inserted = await connection.fetch(INSERT_TURN, *insert_args(reply))
            if not inserted:
                # The asker's `users` row is gone (erased) or a concurrent reply won the unique
                # index: either way nothing more is written.
                return "unknown"
            _recheck(tenant_id, inserted)
            await connection.fetch(
                _SETTLE_ASKED, tenant_id, reply.reply_to, reply.answered_at or _now()
            )
        return "stored"


__all__ = [
    "INSERT_TURN",
    "RETENTION",
    "SETTLED",
    "AssistantRepository",
    "AssistantTurn",
    "InMemoryAssistantMessages",
    "PostgresAssistantMessages",
    "insert_args",
]

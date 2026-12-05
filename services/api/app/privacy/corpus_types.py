"""The corpus -> document-type repository behind `legal_basis.CorpusDocumentTypePort`.

`resolve_document_type` asks "which document type's art. 6 basis governs this corpus?" and gets
its answer here rather than from the uploader. With `corpus_document_types` (`0008_acl_and_corpus`)
empty, every upload is refused `corpus_blocked` — which is correct and stays correct. This module
is the configuration path that was missing, not a relaxation of the gate.

It is written against a narrow `Connection` protocol rather than against a driver, for the same
reason the rest of this package is: the rule stays testable with no database, and the API plane
holds no driver import. The adapter that supplies a real connection is wired in the composition
root, which is another unit's file.

**Every query is tenant-scoped in the statement**, not filtered afterwards, and the tenant id is
a bound parameter in every one — including the writes. Row-level security is a backstop beneath
this (`0008` enables and FORCEs it); the predicate here is the primary control, exactly as
`db/queries/acl.md` requires.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from ..core.logging import StructuredLogger
from ..errors import NotFound, ValidationFailed

_log = StructuredLogger()

# Mirrors `corpus_document_types_type_is_code` in 0008_acl_and_corpus. A document type is a code
# from the tenant's own vocabulary; it is never a string taken out of a document.
DOCUMENT_TYPE_SHAPE = re.compile(r"^[a-z0-9_]{1,64}$")
CORPUS_ID_SHAPE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

MAX_CORPORA_PER_TENANT = 500


class Connection(Protocol):
    """The slice of an asyncpg connection this repository uses. Nothing wider."""

    async def fetchval(self, query: str, *args: Any) -> Any: ...

    async def fetch(self, query: str, *args: Any) -> list[Any]: ...


class ConnectionSource(Protocol):
    """Yields a connection. `async with source() as connection:` — the pool stays in the root."""

    def __call__(self, tenant_id: str) -> Any: ...


@dataclass(frozen=True, slots=True)
class CorpusMapping:
    tenant_id: str
    corpus_id: str
    document_type: str
    active: bool


_RESOLVE = """
    SELECT document_type
      FROM corpus_document_types
     WHERE tenant_id = $1
       AND corpus_id = $2
       AND active
"""

_LIST = """
    SELECT corpus_id, document_type, active
      FROM corpus_document_types
     WHERE tenant_id = $1
     ORDER BY corpus_id
     LIMIT $2
"""

_COUNT = """
    SELECT count(*)
      FROM corpus_document_types
     WHERE tenant_id = $1
       AND corpus_id <> $2
"""

_UPSERT = """
    WITH actor AS (
        SELECT u.user_id
          FROM users AS u
          JOIN memberships AS m
            ON m.tenant_id = u.tenant_id
           AND m.user_id = u.user_id
         WHERE u.tenant_id = $1::uuid
           AND u.external_subject = $4
           AND u.status = 'active'
           AND u.erased_at IS NULL
           AND m.role = 'tenant_admin'
           AND m.revoked_at IS NULL
           AND (m.expires_at IS NULL OR m.expires_at > now())
    )
    INSERT INTO corpus_document_types
                (tenant_id, corpus_id, document_type, configured_by_user_id, active)
         SELECT $1::uuid, $2, $3, actor.user_id, true
           FROM actor
    ON CONFLICT (tenant_id, corpus_id)
      DO UPDATE SET document_type = EXCLUDED.document_type,
                    configured_by_user_id = EXCLUDED.configured_by_user_id,
                    configured_at = now(),
                    active = true
    RETURNING corpus_id
"""

_DEACTIVATE = """
    WITH actor AS (
        SELECT u.user_id
          FROM users AS u
          JOIN memberships AS m
            ON m.tenant_id = u.tenant_id
           AND m.user_id = u.user_id
         WHERE u.tenant_id = $1::uuid
           AND u.external_subject = $3
           AND u.status = 'active'
           AND u.erased_at IS NULL
           AND m.role = 'tenant_admin'
           AND m.revoked_at IS NULL
           AND (m.expires_at IS NULL OR m.expires_at > now())
    )
    UPDATE corpus_document_types AS c
       SET active = false, configured_at = now(), configured_by_user_id = actor.user_id
      FROM actor
     WHERE c.tenant_id = $1::uuid
       AND c.corpus_id = $2
    RETURNING c.corpus_id
"""


class CorpusDocumentTypeRepository:
    """`legal_basis.CorpusDocumentTypePort`, plus the writes the admin route needs."""

    __slots__ = ("_source",)

    def __init__(self, source: ConnectionSource) -> None:
        self._source = source

    async def document_type_for(self, *, tenant_id: str, corpus_id: str) -> str | None:
        """The port method. Returns None for an unmapped or **inactive** corpus.

        Inactive matters: deactivating a corpus has to stop its uploads immediately, so the
        `active` flag is in the WHERE clause rather than checked by the caller.
        """
        if not CORPUS_ID_SHAPE.match(corpus_id or ""):
            # A malformed corpus id resolves to nothing rather than reaching the database.
            return None
        async with self._source(tenant_id) as connection:
            value = await connection.fetchval(_RESOLVE, tenant_id, corpus_id)
        return str(value) if value is not None else None

    async def configure(
        self,
        *,
        tenant_id: str,
        corpus_id: str,
        document_type: str,
        actor_external_subject: str | None,
    ) -> CorpusMapping:
        """Map a corpus to a document type, or re-map it. Idempotent on (tenant, corpus).

        The forwarded subject is resolved to the tenant's UUID user key in the same statement.
        Re-mapping is deliberately allowed and deliberately loud: it changes which legal basis
        governs a corpus, so it is logged as a security event with codes only.
        """
        _assert_corpus_id(corpus_id)
        _assert_document_type(document_type)
        async with self._source(tenant_id) as connection:
            existing = await connection.fetchval(_COUNT, tenant_id, corpus_id)
            if int(existing or 0) >= MAX_CORPORA_PER_TENANT:
                raise ValidationFailed(
                    "tenant has too many configured corpora",
                    field="corpus_id",
                    limit=MAX_CORPORA_PER_TENANT,
                )
            configured = await connection.fetchval(
                _UPSERT, tenant_id, corpus_id, document_type, actor_external_subject
            )
            if configured is None:
                raise NotFound("tenant administrator is not available")
        _log.security(
            "privacy.corpus.document_type_configured",
            tenant_id=tenant_id,
            corpus_id=corpus_id,
            # The document type is a code from a closed tenant vocabulary, not user text.
            kind=document_type,
        )
        return CorpusMapping(
            tenant_id=tenant_id, corpus_id=corpus_id, document_type=document_type, active=True
        )

    async def deactivate(
        self, *, tenant_id: str, corpus_id: str, actor_external_subject: str | None
    ) -> None:
        """Stop a corpus accepting uploads. The row survives as the record of what was configured."""
        _assert_corpus_id(corpus_id)
        async with self._source(tenant_id) as connection:
            result = await connection.fetchval(
                _DEACTIVATE, tenant_id, corpus_id, actor_external_subject
            )
        if result is None:
            raise NotFound("corpus is not configured for this tenant", corpus_id=corpus_id)
        _log.security(
            "privacy.corpus.document_type_deactivated",
            tenant_id=tenant_id,
            corpus_id=corpus_id,
            reason_code="corpus_deactivated",
        )

    async def list_for_tenant(
        self, *, tenant_id: str, limit: int = MAX_CORPORA_PER_TENANT
    ) -> tuple[CorpusMapping, ...]:
        async with self._source(tenant_id) as connection:
            rows = await connection.fetch(_LIST, tenant_id, min(limit, MAX_CORPORA_PER_TENANT))
        return tuple(
            CorpusMapping(
                tenant_id=tenant_id,
                corpus_id=str(row["corpus_id"]),
                document_type=str(row["document_type"]),
                active=bool(row["active"]),
            )
            for row in rows
        )


def _assert_corpus_id(corpus_id: str) -> None:
    if not CORPUS_ID_SHAPE.match(corpus_id or ""):
        raise ValidationFailed("corpus id is not an opaque resource id", field="corpus_id")


def _assert_document_type(document_type: str) -> None:
    if not DOCUMENT_TYPE_SHAPE.match(document_type or ""):
        # The shape is what keeps a filename or a sentence out of this column.
        raise ValidationFailed("document type is not a code", field="document_type")


__all__ = [
    "CORPUS_ID_SHAPE",
    "DOCUMENT_TYPE_SHAPE",
    "MAX_CORPORA_PER_TENANT",
    "Connection",
    "ConnectionSource",
    "CorpusDocumentTypeRepository",
    "CorpusMapping",
]

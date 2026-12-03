"""Composition root: the one place that constructs adapters and attaches them to `app.state`.

Until this module existed `create_app()` wired nothing, so `core.deps.get_adapter` raised
`missing_adapter` on every business route and `RequestContextMiddleware` refused every
authenticated request with `no_membership_source`. The routers, the policy layer and the ports
were all finished; what was missing was the seam that joins them.

Two rules shape what follows.

**Tenancy comes from PostgreSQL, always.** `PostgresTenantMemberships` is the only adapter here
that may decide which tenant a principal belongs to, because that decision is the tenant boundary
itself. There is no in-memory stand-in for it: if the database cannot answer, `resolve_identity`
turns the failure into a refusal (`membership_unavailable`) and the request stops.

**Every other adapter is explicitly provisional.** The in-memory implementations below hold state
in this process only: they are lost on restart, not shared between workers, and are *not* a
source of truth. They exist so the transport seam can be exercised end to end before the
PostgreSQL repositories are written. `wire()` refuses to install them when `API_ENV` is a
production environment, so a half-built plane cannot be deployed by accident.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any, Final

from .core.logging import StructuredLogger
from .core.settings import Settings
from .documents.service import DocumentRow
from .errors import InternalError
from .jobs.idempotency import IdempotencyRecord
from .jobs.schemas import Job
from .jobs.service import JobRecord
from .policy.acl_versions import AclVersionRegistry
from .privacy.schemas import RightsRequestState
from .realtime.service import MAX_RESUME_EVENTS

_log = StructuredLogger()

# asyncpg is the API unit's only database driver. It is imported inside `open_pool` so the domain
# suite keeps running in an environment that has no driver installed.
DEFAULT_POOL_TIMEOUT_SECONDS: Final = 5.0

# Resolves `Remote-User` against `users.external_subject`, never against `email`: the forwarded
# principal is pseudonymous by contract (`core.identity` refuses one containing "@"), and joining
# on an email would make personal data the join key of every authenticated request.
_TENANTS_FOR_PRINCIPAL: Final = """
    SELECT DISTINCT m.tenant_id::text
      FROM memberships m
      JOIN users u ON u.user_id = m.user_id
     WHERE u.external_subject = $1
       AND u.erased_at IS NULL
       AND u.status = 'active'
       AND m.revoked_at IS NULL
       AND (m.expires_at IS NULL OR m.expires_at > now())
     ORDER BY 1
"""


class PostgresTenantMemberships:
    """`TenantMembershipPort` over `memberships` x `users`.

    Returns every tenant recorded for the principal and nothing else. An unknown principal yields
    an empty sequence, which `resolve_identity` treats as "no tenancy" and refuses — the absence
    of a row is never read as permission.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def tenants_for(self, principal: str) -> Sequence[str]:
        rows = await self._pool.fetch(_TENANTS_FOR_PRINCIPAL, principal)
        return [row[0] for row in rows]


class InMemoryAclVersions:
    """`AclVersionStore` with no table behind it.

    `db/migrations` declares no `acl_versions` relation, so there is nothing to read. Returning
    `None` makes `resolve_identity` fall back to `INITIAL_ACL_VERSION`, which keeps the comparison
    in `policy.acl.evaluate` server-value against server-value. `bump_if_newer` is monotonic so a
    concurrent bump cannot move the counter backwards, matching the contract the SQL version will
    have to honour.
    """

    __slots__ = ("_lock", "_versions")

    def __init__(self) -> None:
        self._versions: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def current(self, tenant_id: str) -> str | None:
        return self._versions.get(tenant_id)

    async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
        async with self._lock:
            held = self._versions.get(tenant_id)
            if held is None or _as_int(candidate) > _as_int(held):
                self._versions[tenant_id] = candidate
                return candidate
            return held


class InMemoryDocumentRepository:
    """`DocumentRepository`. Provisional — see the module docstring.

    Every read goes through `_matches`, which compares the caller's scoped filters against the
    stored row. The tenant filter is therefore applied here exactly as it would be in a WHERE
    clause: a row whose `tenant_id` differs is invisible, not merely unranked.
    """

    __slots__ = ("_rows",)

    def __init__(self) -> None:
        self._rows: list[tuple[dict[str, Any], DocumentRow]] = []

    def add(self, keys: Mapping[str, Any], row: DocumentRow) -> None:
        self._rows.append((dict(keys), row))

    async def get(self, *, filters: Mapping[str, Any]) -> DocumentRow | None:
        for keys, row in self._rows:
            if _matches(keys, filters):
                return row
        return None

    async def list(
        self, *, filters: Mapping[str, Any], limit: int, cursor: str | None
    ) -> tuple[Sequence[DocumentRow], str | None]:
        matched = [row for keys, row in self._rows if _matches(keys, filters)]
        start = int(cursor) if cursor and cursor.isdigit() else 0
        page = matched[start : start + limit]
        nxt = str(start + limit) if start + limit < len(matched) else None
        return page, nxt

    async def versions(self, *, filters: Mapping[str, Any]) -> Sequence[Any]:
        row = await self.get(filters=filters)
        return list(getattr(row.metadata, "versions", ())) if row is not None else []


class InMemoryJobRepository:
    """`JobRepository`. Provisional — see the module docstring.

    The write and read sides speak different types on purpose, and the repository is where they
    meet. `insert` takes the internal `JobRecord` (it carries `tenant_id`, which never leaves the
    server), while `get` and `list` return the public `Job` schema — `jobs/router.py` rejects
    anything else with `isinstance(job, Job)` and `JobPage` validates its items. Returning the
    record from a read therefore 500s the route, so the mapping happens here, once.
    """

    __slots__ = ("_records",)

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], JobRecord] = {}

    async def insert(self, record: JobRecord) -> None:
        self._records[(str(record.tenant_id), record.job_id)] = record

    async def mark_publish_failed(self, *, tenant_id: str, job_id: str) -> None:
        # The row stays; only the operator-visible state changes. Dropping it would lose the
        # evidence that a command was accepted but never reached the broker.
        _log.error("job.publish_failed", job_id=job_id, code="publish_failed")

    async def get(self, *, filters: Mapping[str, Any]) -> Job | None:
        tenant_id = str(filters.get("tenant_id", ""))
        job_id = str(filters.get("job_id", ""))
        record = self._records.get((tenant_id, job_id))
        return _as_job(record) if record is not None else None

    async def list(
        self, *, filters: Mapping[str, Any], limit: int = 50, cursor: str | None = None
    ) -> tuple[Sequence[Job], str | None]:
        tenant_id = str(filters.get("tenant_id", ""))
        matched = [record for (held, _), record in self._records.items() if held == tenant_id]
        start = int(cursor) if cursor and cursor.isdigit() else 0
        page = matched[start : start + limit]
        nxt = str(start + limit) if start + limit < len(matched) else None
        return [_as_job(record) for record in page], nxt


class InMemoryRightsRepository:
    """`RightsRepository`. Provisional — see the module docstring."""

    __slots__ = ("_states",)

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], RightsRequestState] = {}

    async def get(self, *, filters: Mapping[str, Any]) -> RightsRequestState | None:
        tenant_id = str(filters.get("tenant_id", ""))
        request_id = str(filters.get("request_id", ""))
        return self._states.get((tenant_id, request_id))

    async def list(self, *, filters: Mapping[str, Any]) -> Sequence[RightsRequestState]:
        tenant_id = str(filters.get("tenant_id", ""))
        return [state for (held, _), state in self._states.items() if held == tenant_id]

    async def save(self, *, tenant_id: str, state: RightsRequestState) -> None:
        self._states[(tenant_id, str(state.request_id))] = state


class InMemoryEventJournal:
    """`EventJournal`. Provisional — see the module docstring.

    The sequence is global rather than per-run, which is all the resume contract needs: `since`
    filters by run and the client only ever compares sequences within one run.
    """

    __slots__ = ("_lock", "_rows", "_sequence")

    def __init__(self) -> None:
        self._rows: list[dict[str, object]] = []
        self._sequence = 0
        self._lock = asyncio.Lock()

    async def append(self, row: dict[str, object]) -> int:
        async with self._lock:
            self._sequence += 1
            self._rows.append({**row, "sequence": self._sequence})
            return self._sequence

    async def since(
        self, *, tenant_id: str, run_id: str, after: int, limit: int
    ) -> Sequence[dict[str, object]]:
        capped = min(limit, MAX_RESUME_EVENTS)
        return [
            row
            for row in self._rows
            if row.get("tenant_id") == tenant_id
            and row.get("run_id") == run_id
            and int(row.get("sequence", 0)) > after
        ][:capped]


class InMemoryIdempotencyStore:
    """`IdempotencyStore`. Provisional — see the module docstring."""

    __slots__ = ("_records",)

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], IdempotencyRecord] = {}

    async def get(self, *, tenant_id: str, key: str) -> IdempotencyRecord | None:
        return self._records.get((tenant_id, key))

    async def put(self, record: IdempotencyRecord) -> None:
        self._records[(record.tenant_id, record.key)] = record


class LoggingPublisher:
    """`Publisher` that records the command instead of sending it.

    No AMQP client is a dependency of this unit yet. Logging the routing key and the payload's
    KEYS — never its values, which carry object references — keeps the publish observable without
    pretending a worker received it.
    """

    __slots__ = ("_published",)

    def __init__(self) -> None:
        self._published: list[tuple[str, str]] = []

    @property
    def published(self) -> Sequence[tuple[str, str]]:
        return tuple(self._published)

    async def publish(
        self, exchange: str, routing_key: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> None:
        self._published.append((exchange, routing_key))
        _log.warn(
            "broker.publish_dropped",
            exchange=exchange,
            routing_key=routing_key,
            payload_keys=",".join(sorted(payload)),
            reason_code="no_broker_client",
        )


async def open_pool(settings: Settings) -> Any:
    """Create the asyncpg pool from the DSN the settings only *reference*.

    `settings.db_dsn` is a `SecretRef`: the value is read here, handed to asyncpg, and never
    stored on a field, logged, or put in an exception message.
    """
    try:
        import asyncpg
    except ModuleNotFoundError as exc:
        raise InternalError(
            "no database driver is installed", reason_code="missing_driver"
        ) from exc

    dsn = settings.db_dsn.resolve()
    # SQLAlchemy-style driver suffixes are a migrations-layer concern; asyncpg wants plain libpq.
    dsn = dsn.replace("postgresql+asyncpg://", "postgresql://").replace(
        "postgresql+psycopg2://", "postgresql://"
    )
    return await asyncpg.create_pool(
        dsn,
        min_size=1,
        max_size=settings.db_pool_size,
        timeout=DEFAULT_POOL_TIMEOUT_SECONDS,
        command_timeout=settings.db_statement_timeout_ms / 1000,
    )


async def wire(app: Any, settings: Settings) -> None:
    """Attach every adapter to `app.state`. Called from the lifespan, before the first request.

    Production refuses the provisional adapters outright: shipping an API whose documents live in
    a dict would lose a tenant's data on the next restart and report success while doing it.
    """
    if settings.is_production:
        raise InternalError(
            "the composition root has no production adapters yet",
            reason_code="provisional_adapters_in_production",
        )

    pool = await open_pool(settings)
    app.state.db_pool = pool
    app.state.tenant_memberships = PostgresTenantMemberships(pool)
    # The registry, not the bare store: `AclVersionSource.current` must return a `str`, and only
    # the registry turns an absent row into `INITIAL_VERSION` and refuses a store that errors.
    # Attaching the store directly makes `resolve_identity` stamp `acl_version=None`, which then
    # fails Pydantic validation deep inside the request instead of at the boundary.
    app.state.acl_version_registry = AclVersionRegistry(InMemoryAclVersions())

    app.state.document_repository = InMemoryDocumentRepository()
    app.state.job_repository = InMemoryJobRepository()
    app.state.rights_repository = InMemoryRightsRepository()
    app.state.event_journal = InMemoryEventJournal()
    app.state.idempotency_store = InMemoryIdempotencyStore()
    app.state.publisher = LoggingPublisher()
    # There is no broker probe yet. Zero is the only honest value while nothing is published:
    # `get_queue_depth` treats an absent depth as over the threshold, which would refuse every
    # job creation on a stack that has no queue at all.
    app.state.queue_depth = 0

    async def database_probe() -> None:
        await pool.fetchval("SELECT 1")

    app.state.readiness_probes = {"database": database_probe}
    _log.info("composition.wired", kind=settings.env, adapters="postgres_memberships+in_memory")


async def dispose(app: Any) -> None:
    """Release the pool. A lifespan that opened one must close it."""
    pool = getattr(app.state, "db_pool", None)
    if pool is not None:
        await pool.close()
        app.state.db_pool = None


def _as_job(record: JobRecord) -> Job:
    """Internal record -> public schema. `tenant_id` is deliberately not carried across: the
    caller's tenant is already established by the request context, and echoing it would put an
    organisation identifier in a response body that never needs one."""
    return Job(
        job_id=record.job_id,
        kind=record.kind,
        state=record.state,
        run_id=record.run_id,
        attempt=record.attempt,
        created_at=record.created_at,
    )


def _matches(keys: Mapping[str, Any], filters: Mapping[str, Any]) -> bool:
    """Every filter the caller scoped must match. A filter naming an absent key never matches,
    so a missing `tenant_id` column cannot widen a query into another tenant's rows."""
    return all(key in keys and str(keys[key]) == str(value) for key, value in filters.items())


def _as_int(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        return -1


__all__ = [
    "InMemoryAclVersions",
    "InMemoryDocumentRepository",
    "InMemoryEventJournal",
    "InMemoryIdempotencyStore",
    "InMemoryJobRepository",
    "InMemoryRightsRepository",
    "LoggingPublisher",
    "PostgresTenantMemberships",
    "dispose",
    "open_pool",
    "wire",
]

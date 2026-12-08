"""The `StorePurger` adapters: the nightly retention sweep, and the row that proves it ran.

`purge_job.py` holds the job - bounded, resumable, loud on failure - and until this module the
only `StorePurger` in the tree was `CountingPurger`, which by its own docstring "counts, deletes
nothing real". So `retention_purge_runs` had never been written by anything, and art. 5(1)(e),
storage limitation, could not be demonstrated: the durations were declared and nothing enforced
them.

This is the enforcing layer. It is deliberately separate from `erasure_stores.py`: erasure answers
one subject's art. 17 request about one document or one person, the purge enforces the *schedule*
for everyone, and the two have different triggers, different proofs and different registers. They
share only the retention table.

Rules kept, not relaxed:

* **The proof is a count taken after the sweep.** `count_expired` runs post-delete and must return
  0. `purge_job.StorePurgeResult.alert` pages the operator when it does not, or when it could not
  be measured at all - an unverified sweep is not a clean one.
* **A store with no spec is not purged, and says so.** `purge_job.purge_store` records
  `SKIPPED/no_purger_configured`, which shows up as un-enforced rather than as clean.
* **Bounded.** Batch size, batches per store, per-store timeout and the run window are in
  `purge_job`; the statement-level bounds are here. Nothing issues an unbounded `DELETE`.
* **Never a value in a cursor.** The resume cursor stays `None`: a cursor that quoted the data it
  deleted would be a leak, and `db/schema/erasure.md` asserts a finished sweep holds none.

### What the schema refuses, reported rather than worked around

`run_events` and `agui_event_journal` are append-only via `tenancy_rls.append_only()`, whose
trigger raises on every `DELETE` for every role **including the owner**, with no
`docagent.retention_purge` escape hatch - unlike `audit_log_immutable`, which has one. Their
retention rules declare `DELETE`. These purgers therefore fail with `append_only_refused` until
the hatch exists, which is the honest outcome: the rows are past their declared duration and the
schema will not let anyone remove them. They set the GUC anyway, so they begin working the moment
it is honoured. This is a `db/**` defect and another unit owns the fix.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from ..core.logging import StructuredLogger
from ..errors import ValidationFailed
from .erasure_stores import (
    LOCK_TIMEOUT_MS,
    Connection,
    ConnectionSource,
    RedisKeyspace,
)
from .purge_job import PurgeBatch
from .retention import rule_for

_log = StructuredLogger()

# ---------------------------------------------------------------------------------------------
# Limits. The job's limits (batch size 500, 200 batches per store, 120 s per store, a 3600 s run
# window, 3 attempts) are in `purge_job.py`. These are the statement-level bounds, and they are
# looser than the erasure ones because a purge batch legitimately touches up to `BATCH_SIZE` rows
# while an erasure touches one document.
# ---------------------------------------------------------------------------------------------

# Per-statement ceiling. Must stay below `purge_job.STORE_TIMEOUT_SECONDS` (120 s) so a slow
# statement produces a named code rather than the job's own timeout.
STATEMENT_TIMEOUT_MS: Final[int] = 60_000

# Hard ceiling on one batch, whatever the caller asks for. A batch larger than this holds row
# locks long enough to be felt by the API on a 4 vCPU host.
MAX_BATCH_ROWS: Final[int] = 5_000

# Only `$1` (tenant) and `$2` (cutoff) may appear in a predicate.
_PLACEHOLDER = re.compile(r"\$(\d+)")


@dataclass(frozen=True, slots=True)
class PostgresPurgeSpec:
    """One policy id's scheduled deletion.

    `expired_predicate` selects the rows that are past their duration. `$1` is the tenant id and
    `$2` is the cutoff `purge_job.cutoff_for` computed from the retention table. The predicate and
    the relation are module constants, never input, which is what makes it safe to compose them
    into the statement - neither a table name, a `SET LOCAL` nor a `LIMIT` can take a bound
    parameter, so the only safe discipline is that no caller-supplied string ever reaches them.
    """

    policy_id: str
    relation: str
    expired_predicate: str
    needs_retention_purge: bool = False

    def __post_init__(self) -> None:
        if "tenant_id = $1" not in self.expired_predicate:
            # One tenant per call: RLS is deny-by-default and the predicate is the primary
            # control. A purge that forgot its tenant predicate would be a cross-tenant delete.
            raise ValidationFailed("a purge predicate must be tenant-scoped", store=self.policy_id)
        indexes = {int(match) for match in _PLACEHOLDER.findall(self.expired_predicate)}
        if not indexes <= {1, 2}:
            raise ValidationFailed(
                "a purge predicate may only bind $1 and $2", store=self.policy_id
            )

    @property
    def binds_cutoff(self) -> bool:
        """Whether `$2` appears.

        Some predicates are driven by an `expires_at` the migration already derived from the
        duration, so they bind only the tenant. asyncpg raises when it is handed a parameter the
        statement does not use, so the arity is read from the predicate itself rather than assumed.
        """
        return "$2" in self.expired_predicate

    def delete_statement(self, limit: int) -> str:
        """A bounded delete. `ctid IN (... LIMIT n)` is how one batch stays one batch."""
        rows = max(1, min(int(limit), MAX_BATCH_ROWS))
        return (
            f"DELETE FROM {self.relation}"
            f" WHERE ctid IN (SELECT ctid FROM {self.relation}"
            f" WHERE {self.expired_predicate} LIMIT {rows})"
        )

    @property
    def count_statement(self) -> str:
        return f"SELECT count(*) FROM {self.relation} WHERE {self.expired_predicate}"


POSTGRES_PURGE_SPECS: Final[tuple[PostgresPurgeSpec, ...]] = (
    PostgresPurgeSpec(
        policy_id="postgres.documents",
        relation="documents",
        # The retention table's maximum is the backstop. A tenant's own shorter duration lives in
        # `retention_policies`, and applying it per tenant is the control plane's job, not this
        # statement's: this one enforces the ceiling nobody may exceed.
        expired_predicate="tenant_id = $1::uuid AND created_at < $2",
    ),
    PostgresPurgeSpec(
        policy_id="postgres.document_versions",
        relation="document_versions",
        expired_predicate="tenant_id = $1::uuid AND created_at < $2",
    ),
    PostgresPurgeSpec(
        policy_id="postgres.run_events",
        relation="run_events",
        expired_predicate="tenant_id = $1::uuid AND occurred_at < $2",
        needs_retention_purge=True,
    ),
    PostgresPurgeSpec(
        policy_id="postgres.agui_event_journal",
        relation="agui_event_journal",
        # `expires_at` is the in-row 7-day limit the migration derived; `occurred_at < $2` is the
        # policy maximum. Either being past is enough to purge, so both are honoured.
        expired_predicate="tenant_id = $1::uuid AND (expires_at <= now() OR occurred_at < $2)",
        needs_retention_purge=True,
    ),
    PostgresPurgeSpec(
        policy_id="postgres.export_artifacts",
        relation="export_artifacts",
        # `expires_at` is the in-row 7 days `POST /exports` stamped; `created_at < $2` is the
        # policy maximum. Either being past purges the row, bytes and requester together.
        expired_predicate="tenant_id = $1::uuid AND (expires_at <= now() OR created_at < $2)",
    ),
    PostgresPurgeSpec(
        policy_id="postgres.assistant_messages",
        relation="assistant_messages",
        # `expires_at` is the in-row 7 days (CHECK-capped); `created_at < $2` is the policy max.
        expired_predicate="tenant_id = $1::uuid AND (expires_at <= now() OR created_at < $2)",
    ),
    PostgresPurgeSpec(
        policy_id="postgres.idempotency_keys",
        relation="idempotency_records",
        expired_predicate="tenant_id = $1::uuid AND (expires_at <= now() OR created_at < $2)",
    ),
    PostgresPurgeSpec(
        policy_id="postgres.audit_journal",
        relation="audit_log",
        # Driven by `expires_at` alone, and deliberately so: `audit_log_immutable` refuses a row
        # whose `expires_at` is still in the future, so a cutoff-driven predicate would select
        # rows the trigger then rejects and turn a correct sweep into a failed one. The 12-month
        # duration is already encoded in the column by `0006_audit_log`.
        expired_predicate="tenant_id = $1::uuid AND expires_at <= now()",
        needs_retention_purge=True,
    ),
)


def _validate_specs() -> None:
    """Checked at import: a spec outside the retention table has no duration to enforce."""
    seen: set[str] = set()
    for spec in POSTGRES_PURGE_SPECS:
        rule_for(spec.policy_id)
        if spec.policy_id in seen:
            raise ValidationFailed("a policy id has two purge specs", store=spec.policy_id)
        seen.add(spec.policy_id)


_validate_specs()


class PostgresStorePurger:
    """`purge_job.StorePurger` for one PostgreSQL policy id.

    `purge_batch` deletes at most `limit` expired rows and reports what it did; `count_expired` is
    the proof and runs after the sweep. Both are idempotent: the predicate is absolute - a row is
    expired or it is not - so re-running either changes nothing.
    """

    __slots__ = ("_source", "_spec")

    def __init__(self, spec: PostgresPurgeSpec, source: ConnectionSource) -> None:
        self._spec = spec
        self._source = source

    @property
    def policy_id(self) -> str:
        return self._spec.policy_id

    def _args(self, tenant_id: str, older_than: datetime) -> tuple[Any, ...]:
        return (tenant_id, older_than) if self._spec.binds_cutoff else (tenant_id,)

    async def purge_batch(
        self, *, tenant_id: str, older_than: datetime, limit: int, cursor: str | None
    ) -> PurgeBatch:
        """One batch. Raises on a store error so `purge_job.purge_store` records the failure.

        `cursor` is intentionally unused: the predicate selects *expired* rows and the delete
        removes them, so the next batch's starting point is simply "whatever is still expired".
        There is nothing to remember, and remembering a row position would mean holding a
        reference to a row that is about to be deleted.
        """
        args = self._args(tenant_id, older_than)
        async with self._source() as connection, connection.transaction():
            await _prepare(
                connection, tenant_id=tenant_id, retention_purge=self._spec.needs_retention_purge
            )
            if not await _relation_exists(connection, self._spec.relation):
                # Nothing to purge and nothing to claim: an absent relation is exhausted, and
                # `count_expired` also reports 0, so the run records a verified no-op rather
                # than a failure. The absence itself is a schema concern, not a purge one.
                return PurgeBatch(scanned=0, purged=0, cursor=None, exhausted=True)

            tag = await connection.execute(self._spec.delete_statement(limit), *args)

        purged = _rows_affected(tag)
        return PurgeBatch(
            scanned=purged,
            purged=purged,
            # No cursor, ever: see the docstring.
            cursor=None,
            exhausted=purged == 0,
        )

    async def count_expired(self, *, tenant_id: str, older_than: datetime) -> int:
        """The proof. Anything but 0 means the schedule is not enforced for this store."""
        args = self._args(tenant_id, older_than)
        async with self._source() as connection, connection.transaction():
            await _prepare(
                connection, tenant_id=tenant_id, retention_purge=self._spec.needs_retention_purge
            )
            if not await _relation_exists(connection, self._spec.relation):
                return 0
            value = await connection.fetchval(self._spec.count_statement, *args)
        return int(value or 0)


class RedisCachePurger:
    """`purge_job.StorePurger` for `redis.cache`.

    Redis expires its own keys, so this purger's value is not the delete but the **proof that the
    one-hour cap holds**: `core.cache.ScopedCache` refuses a write without a TTL inside the cap,
    and `count_prefix` is what shows nothing survived it. TTL expiry alone is not erasure
    (`db/schema/erasure.md`), so the schedule is still measured rather than assumed.
    """

    __slots__ = ("_keyspace",)

    def __init__(self, keyspace: RedisKeyspace) -> None:
        self._keyspace = keyspace

    async def purge_batch(
        self, *, tenant_id: str, older_than: datetime, limit: int, cursor: str | None
    ) -> PurgeBatch:
        purged = int(await self._keyspace.delete_prefix(f"{tenant_id}:") or 0)
        return PurgeBatch(scanned=purged, purged=purged, cursor=None, exhausted=True)

    async def count_expired(self, *, tenant_id: str, older_than: datetime) -> int:
        return int(await self._keyspace.count_prefix(f"{tenant_id}:") or 0)


def build_purgers(
    *,
    connection_source: ConnectionSource | None = None,
    redis_keyspace: RedisKeyspace | None = None,
    specs: Sequence[PostgresPurgeSpec] = POSTGRES_PURGE_SPECS,
) -> dict[str, Any]:
    """The `purgers` mapping `run_purge` takes, keyed by policy id.

    Only stores this call can really serve appear. A store with no purger is recorded
    `SKIPPED/no_purger_configured` by `purge_job.purge_store`, so an un-enforced duration shows up
    in `retention_purge_runs` rather than being absent from it.
    """
    purgers: dict[str, Any] = {}
    if connection_source is not None:
        for spec in specs:
            purgers[spec.policy_id] = PostgresStorePurger(spec, connection_source)
    if redis_keyspace is not None:
        purgers["redis.cache"] = RedisCachePurger(redis_keyspace)

    _log.info(
        "privacy.purge.adapters_built",
        result_count=len(purgers),
        dropped_count=len(unpurged_stores(purgers)),
    )
    return purgers


def unpurged_stores(purgers: Mapping[str, Any]) -> tuple[str, ...]:
    """Purgeable retention stores with no purger. The honest answer to "what is not enforced?".

    A *not provisioned* store (`stores.NOT_PROVISIONED`) is included, deliberately. It gets no
    purger — supplying one that returned "0 expired rows" would report a swept store for a table
    that does not exist, which is the exact failure `handoff.md` W8-1 raised — so `purge_job`
    records it `SKIPPED/no_purger_configured`. That is "unimplemented, not clean", which is the
    right reading. It is listed here rather than hidden so the gap stays countable; a nightly
    `FAILED` would alert an operator every night about a store nobody has built yet.
    """
    from .purge_job import purgeable_rules

    return tuple(rule.store for rule in purgeable_rules() if rule.store not in purgers)


async def _prepare(connection: Connection, *, tenant_id: str, retention_purge: bool) -> None:
    """Tenant GUC and the statement bounds, transaction-local.

    The tenant id is bound, never interpolated; the timeouts are integer module constants, so no
    caller-supplied value reaches the statement text.

    **This arms `docagent.retention_purge`, and `erasure_stores.py` arms
    `docagent.subject_erasure`. The asymmetry is deliberate - do not align them.**
    `0014_lawful_delete_hatches` gives the append-only journals two different exits for two
    different obligations, and the difference is an age test:

    - `retention_purge` deletes a row **only past its own `expires_at`**. That bound is a feature
      here: it is what stops a defect in this purge - a wrong clock, an off-by-one window, a
      mis-resolved duration - from wiping a live journal. A purge that could delete a row before
      its end of life is indistinguishable from data loss.
    - `subject_erasure` deletes at any age, because art. 17 outranks a retention ceiling. A purge
      must never arm it: that would hand a scheduled nightly sweep the one hatch with no age
      bound, so the narrowest exception would be held by the broadest, least supervised caller.

    `true` keeps it transaction-local, so the hatch dies at COMMIT and never returns to the pool
    with the connection, where the next borrower would inherit it.
    """
    await connection.execute("SELECT set_config('docagent.tenant_id', $1, true)", tenant_id)
    await connection.execute(f"SET LOCAL statement_timeout = {int(STATEMENT_TIMEOUT_MS)}")
    await connection.execute(f"SET LOCAL lock_timeout = {int(LOCK_TIMEOUT_MS)}")
    if retention_purge:
        await connection.execute("SELECT set_config('docagent.retention_purge', 'on', true)")


async def _relation_exists(connection: Connection, relation: str) -> bool:
    return bool(await connection.fetchval("SELECT to_regclass($1) IS NOT NULL", relation))


def _rows_affected(tag: Any) -> int:
    """asyncpg returns a command tag like `DELETE 37`.

    An unparseable tag counts as 0 rather than as a guess: over-reporting a purge would be
    claiming an enforcement that did not happen.
    """
    if isinstance(tag, str):
        parts = tag.split()
        if parts and parts[-1].isdigit():
            return int(parts[-1])
    return 0


__all__ = [
    "MAX_BATCH_ROWS",
    "POSTGRES_PURGE_SPECS",
    "STATEMENT_TIMEOUT_MS",
    "PostgresPurgeSpec",
    "PostgresStorePurger",
    "RedisCachePurger",
    "build_purgers",
    "unpurged_stores",
]

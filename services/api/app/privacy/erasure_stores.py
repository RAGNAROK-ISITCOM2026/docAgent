"""The `StoreEraser` adapters: the layer that actually deletes, and proves it.

`erasure.py` holds the orchestrator and the proof state machine, and until this module **no
`StoreEraser` existed for any store**. Every store therefore reported `no_eraser_configured` ->
`unverifiable`, which is fail-closed and correct, but it meant arts. 5(1)(e) and 17 were
undemonstrable: the checklist described work no code performed.

This module supplies the executors for the stores that exist today - the PostgreSQL tables, Redis
and the queue. It does **not** widen the orchestrator's contract, and it does not relax a single
rule:

* **Never report "erased" without proof.** Every spec carries verification SQL that runs *after*
  the statements, in the same transaction, and returns a count. `proof_count` is rows still
  matching; anything but 0 keeps the request open.
* **A store with no adapter stays absent.** `build_erasers` only returns entries it can really
  serve. An absent adapter reads as `no_eraser_configured` in `erasure._run_one`, never as a
  clean sweep. A store whose *relation does not exist* is reported `relation_absent` rather than
  "0 rows matched", because a missing table is schema drift, not an empty table.
* **Idempotent.** Every statement is a `DELETE`/`UPDATE` by a tenant-scoped predicate and every
  verification is a count, so a re-run after a crash or a retry changes nothing and still proves.
* **No driver message ever escapes.** Failures are translated to codes from the SQLSTATE
  (`_code_for_sqlstate`); a PostgreSQL error message can quote the row it refused.

### Two schema facts this module reports rather than hides

Both were established by execution against the live dev schema at revision `0011_run_documents`,
and both are `db/**` defects, which another unit owns. They are encoded here as precise codes so
the failure names itself instead of surfacing as an opaque driver error:

1. **FIXED in the schema, and this module now arms the right hatch.** `run_events` and
   `agui_event_journal` used to be append-only with **no** lawful exit: `tenancy_rls.append_only()`
   installed a trigger that raised on every `UPDATE` and `DELETE` for every role including the
   owner. Because `jobs -> documents`, `runs -> jobs` and both journals' FKs are all
   `ON DELETE CASCADE`, `DELETE FROM documents` reached that trigger and failed, so a document
   that had ever been processed could not be erased by anyone.

   `0014_lawful_delete_hatches` fixes it with **two** exits, and they are not interchangeable:
   `docagent.subject_erasure` permits a DELETE at any age, because art. 17 outranks a retention
   ceiling; `docagent.retention_purge` permits one only past the row's own `expires_at`. `UPDATE`
   keeps no hatch at all - a journal that can be rewritten is not evidence.

   **This module used to arm `retention_purge`, which is the wrong one, and that was its own
   art. 17 defect** rather than a harmless mismatch. `agui_event_journal.expires_at` is a
   generated column (`occurred_at` + 7 days), so every live row is inside its retention window
   by construction, and the retention hatch's age bound refuses it. Measured on a fresh row:

       DELETE + docagent.retention_purge   -> ERROR: row is still inside its retention window
       DELETE + docagent.subject_erasure   -> 0 rows left
       DELETE FROM documents + retention_purge -> refused through the cascade, same reason

   So the adapter would have reported `FAILED` on every subject erasure of a recently-processed
   document. It now arms `subject_erasure` (`needs_subject_erasure`), transaction-local, per
   store. **`0014` is written and not yet applied**, so against a database still at `0013` these
   erasers correctly report `append_only_refused` and the request stays open.

2. **`postgres.upload_sessions` has no table.** It is a policy id in `RETENTION_TABLE` and a
   store on every mutating checklist, and no migration creates an `upload_sessions` relation. Its
   eraser reports `relation_absent`, so the gap stays visible and the request stays open.

Nothing here logs a filename, an email, a subject identity or a returned row. The proof is a
count; a sweep that quoted what it deleted would itself be the leak.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final, Protocol

from ..core.logging import StructuredLogger
from ..errors import ValidationFailed
from .erasure import ErasureTarget, StoreProof
from .erasure_vectors import QdrantChunksEraser, VectorPoints
from .retention import ALL_STORES, rule_for
from .schemas import RightsScope
from .stores import NOT_PROVISIONED

_log = StructuredLogger()

# ---------------------------------------------------------------------------------------------
# Limits. Part of the Definition of Done, and stated here because this runs beside a live API on
# one 8 GB / 4 vCPU VPS. The per-store timeout and the sweep budget live in `erasure.py`; these
# are the statement-level bounds that keep one eraser from holding a long transaction.
# ---------------------------------------------------------------------------------------------

# Per-statement ceiling, set as a transaction-local `statement_timeout`. Smaller than
# `erasure.STORE_TIMEOUT_SECONDS` (30 s) on purpose: the statement must lose before the
# orchestrator's timeout fires, so the verdict is a named code rather than `store_timeout`.
STATEMENT_TIMEOUT_MS: Final[int] = 10_000

# Transaction-local lock wait. An erasure that cannot take its row locks promptly must fail and
# be retried, not block an API request holding the same rows.
LOCK_TIMEOUT_MS: Final[int] = 3_000


class Connection(Protocol):
    """The slice of an asyncpg connection these erasers use. Nothing wider.

    Deliberately close to `corpus_types.Connection`, plus `transaction()`: every erasure runs in
    one transaction so the statements and their verification see one snapshot, and so `SET LOCAL`
    actually scopes to the work.
    """

    async def fetchval(self, query: str, *args: Any) -> Any: ...

    async def execute(self, query: str, *args: Any) -> Any: ...

    def transaction(self) -> Any: ...


class ConnectionSource(Protocol):
    """Yields a connection: `async with source() as connection:`. The pool stays in the root."""

    def __call__(self) -> Any: ...


class RedisKeyspace(Protocol):
    """The slice of a Redis client the cache eraser needs.

    `count_prefix` is **not** on `core.cache.CacheBackend`, and that is the point: the cache port
    only needs to invalidate, whereas an erasure needs to *prove* the keys are gone. TTL expiry
    is not erasure (`db/schema/erasure.md`), so the proof is a scan that returns nothing.
    """

    async def delete_prefix(self, prefix: str) -> int: ...

    async def count_prefix(self, prefix: str) -> int: ...


class QueueReferences(Protocol):
    """The slice of the broker the queue eraser needs.

    RabbitMQ carries references, never content, so there is nothing in a message to redact - but a
    queued job would resume processing, so the referencing messages must go and their absence must
    be shown.
    """

    async def discard_references(self, *, tenant_id: str, reference: str) -> int: ...

    async def count_references(self, *, tenant_id: str, reference: str) -> int: ...


# ---------------------------------------------------------------------------------------------
# SQLSTATE -> code. A driver's message can quote the row it refused, so only a mapped code or the
# exception class name ever leaves this module.
# ---------------------------------------------------------------------------------------------

_SQLSTATE_CODES: Final[dict[str, str]] = {
    # raise_exception / restrict_violation from an append-only trigger. Finding 1 above.
    "P0001": "append_only_refused",
    "23001": "append_only_refused",
    "42P01": "relation_absent",
    "42501": "insufficient_privilege",
    "40001": "serialisation_failure",
    "40P01": "deadlock_detected",
    "55P03": "lock_not_available",
    "57014": "statement_timeout",
    "23503": "foreign_key_violation",
    "23514": "check_violation",
}


def _code_for_sqlstate(exc: BaseException) -> str:
    """A named code from the SQLSTATE, never the driver's message."""
    sqlstate = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
    if isinstance(sqlstate, str) and sqlstate:
        return _SQLSTATE_CODES.get(sqlstate) or f"sqlstate_{sqlstate}"[:64]
    return type(exc).__name__[:64].lower()


# ---------------------------------------------------------------------------------------------
# The PostgreSQL specs. One per policy id, derived from `db/schema/erasure.md`.
#
# Bind order is fixed everywhere: $1 = tenant_id (cast to uuid), $2 = the scope target - the
# document id for a document-scoped request, the subject's user id for a subject-scoped one.
# Both are bound parameters in every statement, including the writes, and the tenant predicate is
# in the statement rather than applied afterwards (`db/queries/acl.md`). RLS is the backstop
# beneath that, not the control.
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ErasurePlan:
    """What one store owes for one scope: the writes, then the counts that prove them."""

    statements: tuple[str, ...]
    verifications: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.verifications:
            # A plan with no verification could only ever report an unproven success.
            raise ValidationFailed("an erasure plan needs at least one verification query")
        for query in self.verifications:
            if not query.lstrip().lower().startswith("select count"):
                # The same rule `erasure_register` enforces on a stored verification query.
                raise ValidationFailed("a verification query must be a count")


@dataclass(frozen=True, slots=True)
class PostgresErasureSpec:
    """One policy id's erasure against PostgreSQL.

    `plans` maps a scope to its plan. A scope that is absent is **refused** with the code in
    `refusals`, or `scope_not_supported` - never silently treated as nothing to do.
    """

    policy_id: str
    relation: str
    plans: Mapping[RightsScope, ErasurePlan]
    refusals: Mapping[RightsScope, str] = field(default_factory=dict)
    # Arm the art. 17 hatch (`docagent.subject_erasure`) for this store's transaction, because
    # this statement reaches an append-only trigger - directly, or through a cascade.
    #
    # It was `needs_retention_purge` and armed `docagent.retention_purge`, which is the WRONG
    # hatch for an erasure and was proven to refuse one. `0014_lawful_delete_hatches` gives the
    # journals two separate exits and they are not interchangeable: `retention_purge` is bounded
    # by the row's own `expires_at`, `subject_erasure` is not, because art. 17 outranks a
    # retention ceiling. Measured against the live schema on a *fresh* `agui_event_journal` row:
    #
    #   DELETE ... + docagent.retention_purge  -> ERROR: row is still inside its retention window
    #   DELETE ... + docagent.subject_erasure  -> 0 rows left
    #   DELETE FROM documents + retention_purge -> refused through the cascade, same reason
    #
    # So a subject whose document had any AG-UI event in the last 7 days could not be erased.
    # Fail-closed, and therefore invisible: it never leaks, it simply never succeeds, and it
    # presents exactly like the defect `0014` fixed.
    needs_subject_erasure: bool = False


_DOCUMENTS = PostgresErasureSpec(
    policy_id="postgres.documents",
    relation="documents",
    plans={
        RightsScope.DOCUMENT: ErasurePlan(
            statements=(
                # The erased marker first, so a crash between the two leaves a row that every ACL
                # path already denies (`policy/acl.py` denies `erased` before any grant is
                # consulted). `documents_erased_is_consistent` makes the state and the timestamp
                # all-or-nothing, so this cannot half-apply.
                """
                UPDATE documents
                   SET lifecycle_state = 'erased', erased_at = now()
                 WHERE tenant_id = $1::uuid AND document_id = $2 AND erased_at IS NULL
                """,
                # Then the row, which cascades to versions, blocks, acl, jobs and reports.
                "DELETE FROM documents WHERE tenant_id = $1::uuid AND document_id = $2",
            ),
            verifications=(
                "SELECT count(*) FROM documents WHERE tenant_id = $1::uuid AND document_id = $2",
            ),
        )
    },
    refusals={
        # `db/schema/erasure.md` says the owner is "reassigned to the tenant's service user". No
        # migration defines a service user, and `users` has no column or status that marks one, so
        # there is nothing to reassign to. Inventing an owner would be worse than refusing.
        RightsScope.SUBJECT: "service_user_undefined",
    },
    # The cascade, not this statement, is what needs the hatch - and that is exactly why it was
    # missed. `DELETE FROM documents` fires no append-only trigger of its own, but
    # `documents -> jobs -> runs -> {run_events, agui_event_journal}` is `ON DELETE CASCADE`
    # throughout (`confdeltype = 'c'` on all four, read from `pg_constraint`), and a row trigger
    # fires on a cascaded delete. So the one store whose erasure matters most was the one with no
    # hatch armed at all.
    needs_subject_erasure=True,
)

_DOCUMENT_VERSIONS = PostgresErasureSpec(
    policy_id="postgres.document_versions",
    relation="document_versions",
    plans={
        RightsScope.DOCUMENT: ErasurePlan(
            # Explicit, not left to the cascade: this store owes its own proof, and the delete must
            # be correct whether or not `postgres.documents` ran first - idempotence, and a resumed
            # sweep can reach this store on its own.
            statements=(
                "DELETE FROM document_versions WHERE tenant_id = $1::uuid AND document_id = $2",
            ),
            verifications=(
                """
                SELECT count(*) FROM document_versions
                 WHERE tenant_id = $1::uuid AND document_id = $2
                """,
                # `document_blocks` cascades from the version and has no policy id of its own, so
                # its residual is counted here rather than going unproven.
                """
                SELECT count(*) FROM document_blocks
                 WHERE tenant_id = $1::uuid AND document_id = $2
                """,
            ),
        )
    },
    refusals={RightsScope.SUBJECT: "service_user_undefined"},
)

_UPLOAD_SESSIONS = PostgresErasureSpec(
    policy_id="postgres.upload_sessions",
    # No migration creates this relation. The eraser exists so the gap is reported as
    # `relation_absent` against a named store, rather than as a missing adapter.
    relation="upload_sessions",
    plans={},
    refusals={
        RightsScope.DOCUMENT: "relation_absent",
        RightsScope.SUBJECT: "relation_absent",
    },
)

_RUN_EVENTS = PostgresErasureSpec(
    policy_id="postgres.run_events",
    relation="run_events",
    plans={
        RightsScope.DOCUMENT: ErasurePlan(
            statements=(
                # Refused today by `run_events_append_only` (proven by execution). Kept exactly as
                # the retention table declares the action, so this starts working when the purge
                # exit is added, and reports `append_only_refused` until then.
                """
                DELETE FROM run_events e
                 USING runs r, jobs j
                 WHERE e.tenant_id = $1::uuid
                   AND r.tenant_id = e.tenant_id AND r.run_id = e.run_id
                   AND j.tenant_id = r.tenant_id AND j.job_id = r.job_id
                   AND j.document_id = $2
                """,
            ),
            verifications=(
                """
                SELECT count(*) FROM run_events e
                  JOIN runs r ON r.tenant_id = e.tenant_id AND r.run_id = e.run_id
                  JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id
                 WHERE e.tenant_id = $1::uuid AND j.document_id = $2
                """,
            ),
        )
    },
    refusals={RightsScope.SUBJECT: "scope_not_supported"},
    needs_subject_erasure=True,
)


def _run_output_spec(policy_id: str, relation: str, alias: str) -> PostgresErasureSpec:
    """A store a RUN wrote, erased by the document that run was about.

    The three of them — reports, findings, analyses — share one join path and one argument
    shape, so they share one builder: a difference between them here would be a bug, not a
    design. The path is `<relation> -> runs -> jobs -> document_id`, the same one
    `postgres.run_events` and `postgres.agui_event_journal` already take.

    The DELETE is written out even though all three declare `ON DELETE CASCADE` from `runs`.
    Two reasons, both load-bearing: this store owes its own PROOF, and nothing guarantees the
    run row goes first — a resumed sweep can reach this store alone and must still be correct.

    SUBJECT scope is refused rather than planned. A claim or a finding is reached through the
    document it is about; erasing "everything about a person" across these tables needs a
    subject-to-document mapping this plane does not have, and guessing one would either miss
    rows or delete another person's. `needs_subject_erasure` records that the gap is known.
    """
    return PostgresErasureSpec(
        policy_id=policy_id,
        relation=relation,
        plans={
            RightsScope.DOCUMENT: ErasurePlan(
                statements=(
                    f"""
                    DELETE FROM {relation} {alias}
                     USING runs r, jobs j
                     WHERE {alias}.tenant_id = $1::uuid
                       AND r.tenant_id = {alias}.tenant_id AND r.run_id = {alias}.run_id
                       AND j.tenant_id = r.tenant_id AND j.job_id = r.job_id
                       AND j.document_id = $2
                    """,
                ),
                verifications=(
                    f"""
                    SELECT count(*) FROM {relation} {alias}
                      JOIN runs r ON r.tenant_id = {alias}.tenant_id AND r.run_id = {alias}.run_id
                      JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id
                     WHERE {alias}.tenant_id = $1::uuid AND j.document_id = $2
                    """,
                ),
            )
        },
        refusals={RightsScope.SUBJECT: "scope_not_supported"},
        needs_subject_erasure=True,
    )


# A report quotes the document, a finding asserts something about it, and a claim repeats what
# it said. All three go when the document does -- a quote outliving its source is the one
# erasure outcome that cannot be defended.
_REPORT_VERSIONS = _run_output_spec("postgres.report_versions", "report_versions", "v")
_FINDINGS = _run_output_spec("postgres.findings", "findings", "f")
_RUN_ANALYSES = _run_output_spec("postgres.run_analyses", "run_analyses", "a")


# Unlike the three run outputs above, an export row names its REQUESTER, so subject scope is
# planned rather than refused: the subject's own requests go, whatever document they rendered.
# Keyed on `requested_by_user_id` (the `users.user_id` uuid every subject plan binds), never on
# `requested_by`: that column holds the forwarded `external_subject`, which a uuid never equals,
# so a plan on it would delete nothing and still prove a zero residual.
_EXPORT_ARTIFACTS = PostgresErasureSpec(
    policy_id="postgres.export_artifacts",
    relation="export_artifacts",
    plans={
        RightsScope.DOCUMENT: ErasurePlan(
            statements=(
                """
                DELETE FROM export_artifacts e
                 USING runs r, jobs j
                 WHERE e.tenant_id = $1::uuid
                   AND r.tenant_id = e.tenant_id AND r.run_id = e.run_id
                   AND j.tenant_id = r.tenant_id AND j.job_id = r.job_id
                   AND j.document_id = $2
                """,
            ),
            verifications=(
                """
                SELECT count(*) FROM export_artifacts e
                  JOIN runs r ON r.tenant_id = e.tenant_id AND r.run_id = e.run_id
                  JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id
                 WHERE e.tenant_id = $1::uuid AND j.document_id = $2
                """,
            ),
        ),
        RightsScope.SUBJECT: ErasurePlan(
            statements=(
                """
                DELETE FROM export_artifacts
                 WHERE tenant_id = $1::uuid AND requested_by_user_id = $2::uuid
                """,
            ),
            verifications=(
                """
                SELECT count(*) FROM export_artifacts
                 WHERE tenant_id = $1::uuid AND requested_by_user_id = $2::uuid
                """,
            ),
        ),
    },
)


# A chat turn names the document it was about (`document_id`) and its asker (`owner_user_id`, the
# `users.user_id` resolved at insert), so both scopes are planned. A reply carries the same two
# columns as the turn it answers, so it is reached directly, and the `reply_to` cascade covers it
# again if only the user turn matched.
_ASSISTANT_MESSAGES = PostgresErasureSpec(
    policy_id="postgres.assistant_messages",
    relation="assistant_messages",
    plans={
        RightsScope.DOCUMENT: ErasurePlan(
            statements=(
                """
                DELETE FROM assistant_messages
                 WHERE tenant_id = $1::uuid AND document_id = $2
                """,
            ),
            verifications=(
                """
                SELECT count(*) FROM assistant_messages
                 WHERE tenant_id = $1::uuid AND document_id = $2
                """,
            ),
        ),
        RightsScope.SUBJECT: ErasurePlan(
            statements=(
                """
                DELETE FROM assistant_messages
                 WHERE tenant_id = $1::uuid AND owner_user_id = $2::uuid
                """,
            ),
            verifications=(
                """
                SELECT count(*) FROM assistant_messages
                 WHERE tenant_id = $1::uuid AND owner_user_id = $2::uuid
                """,
            ),
        ),
    },
)


_AGUI_JOURNAL = PostgresErasureSpec(
    policy_id="postgres.agui_event_journal",
    relation="agui_event_journal",
    plans={
        RightsScope.DOCUMENT: ErasurePlan(
            statements=(
                """
                DELETE FROM agui_event_journal e
                 USING runs r, jobs j
                 WHERE e.tenant_id = $1::uuid
                   AND r.tenant_id = e.tenant_id AND r.run_id = e.run_id
                   AND j.tenant_id = r.tenant_id AND j.job_id = r.job_id
                   AND j.document_id = $2
                """,
            ),
            verifications=(
                """
                SELECT count(*) FROM agui_event_journal e
                  JOIN runs r ON r.tenant_id = e.tenant_id AND r.run_id = e.run_id
                  JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id
                 WHERE e.tenant_id = $1::uuid AND j.document_id = $2
                """,
            ),
        )
    },
    refusals={RightsScope.SUBJECT: "scope_not_supported"},
    needs_subject_erasure=True,
)

_IDEMPOTENCY = PostgresErasureSpec(
    policy_id="postgres.idempotency_keys",
    relation="idempotency_records",
    plans={
        RightsScope.SUBJECT: ErasurePlan(
            statements=(
                # `response_json` is the only body-shaped column in the schema, so the row is
                # deleted rather than anonymised.
                """
                DELETE FROM idempotency_records
                 WHERE tenant_id = $1::uuid AND (user_id = $2::uuid OR expires_at <= now())
                """,
            ),
            verifications=(
                """
                SELECT count(*) FROM idempotency_records
                 WHERE tenant_id = $1::uuid AND (user_id = $2::uuid OR expires_at <= now())
                """,
            ),
        )
    },
    refusals={
        # The table is keyed by tenant and user, not by document: an idempotency key records a
        # request, not a document. A document-scoped request does not reach it.
        RightsScope.DOCUMENT: "scope_not_supported",
    },
)

_AUDIT_JOURNAL = PostgresErasureSpec(
    policy_id="postgres.audit_journal",
    relation="audit_log",
    plans={
        RightsScope.SUBJECT: ErasurePlan(
            statements=(
                # `audit_log` itself is NOT erased: 12 months under the legal-obligation basis,
                # and `audit_log_immutable` refuses every UPDATE outright. Erasure breaks the
                # *link* instead, by anonymising the `users` row that could resolve the pseudonym
                # - exactly what `db/schema/erasure.md` prescribes. `users_erased_consistent`
                # ties `status` and `erased_at` together, so this cannot half-apply.
                """
                UPDATE users
                   SET email = 'erased+' || user_id::text || '@invalid.local',
                       full_name = NULL,
                       external_subject = NULL,
                       last_seen_at = NULL,
                       status = 'erased',
                       erased_at = coalesce(erased_at, now()),
                       updated_at = now()
                 WHERE tenant_id = $1::uuid AND user_id = $2::uuid
                """,
                "DELETE FROM memberships WHERE tenant_id = $1::uuid AND user_id = $2::uuid",
            ),
            verifications=(
                # The register's own query: the row survives, but nothing resolvable is left on it.
                """
                SELECT count(*) FROM users
                 WHERE tenant_id = $1::uuid AND user_id = $2::uuid
                   AND (full_name IS NOT NULL OR external_subject IS NOT NULL
                        OR last_seen_at IS NOT NULL
                        OR email NOT LIKE 'erased+%@invalid.local')
                """,
                "SELECT count(*) FROM memberships WHERE tenant_id = $1::uuid AND user_id = $2::uuid",
            ),
        ),
        RightsScope.DOCUMENT: ErasurePlan(
            # Nothing is mutated: the journal is the evidence that the erasure happened, retained
            # under art. 6(1)(c). The declared action is PSEUDONYMISE, and for a document-scoped
            # request the proof is that the invariant *already holds* - every entry about this
            # document names its actor by pseudonym only. That is a real, falsifiable count, not
            # an assumption, which is why this plan has a verification and no statements.
            statements=(),
            verifications=(
                """
                SELECT count(*) FROM audit_log
                 WHERE tenant_id = $1::uuid AND object_ref = $2
                   AND actor_kind = 'user' AND actor_pseudonym IS NULL
                """,
            ),
        ),
    },
)

POSTGRES_SPECS: Final[tuple[PostgresErasureSpec, ...]] = (
    _DOCUMENTS,
    _DOCUMENT_VERSIONS,
    _REPORT_VERSIONS,
    _FINDINGS,
    _RUN_ANALYSES,
    _EXPORT_ARTIFACTS,
    _ASSISTANT_MESSAGES,
    _UPLOAD_SESSIONS,
    _RUN_EVENTS,
    _AGUI_JOURNAL,
    _IDEMPOTENCY,
    _AUDIT_JOURNAL,
)


def _validate_specs() -> None:
    """Checked at import: a spec for a store the retention table does not know, or a scope that is
    both planned and refused, is a defect that must not wait for an erasure request to surface."""
    seen: set[str] = set()
    for spec in POSTGRES_SPECS:
        rule_for(spec.policy_id)  # raises for a store outside the retention table
        if spec.policy_id in seen:
            raise ValidationFailed("a policy id has two specs", store=spec.policy_id)
        seen.add(spec.policy_id)
        for scope in spec.plans:
            if scope in spec.refusals:
                raise ValidationFailed(
                    "a scope cannot be both planned and refused", store=spec.policy_id
                )


_validate_specs()


class PostgresStoreEraser:
    """`erasure.StoreEraser` for one PostgreSQL policy id.

    One transaction per call: the tenant GUC and the two timeouts, then the statements, then the
    verification counts. Statements and proof share one snapshot, so the count cannot be read from
    a state the writes did not produce.
    """

    __slots__ = ("_source", "_spec")

    def __init__(self, spec: PostgresErasureSpec, source: ConnectionSource) -> None:
        self._spec = spec
        self._source = source

    @property
    def policy_id(self) -> str:
        return self._spec.policy_id

    async def erase(self, target: ErasureTarget) -> StoreProof:
        scope_target = _scope_target(target)
        plan = self._spec.plans.get(target.scope)
        if plan is None or scope_target is None:
            # Refused, with the reason named. Never read as "nothing to do".
            return StoreProof.unverifiable(
                error_code=self._spec.refusals.get(target.scope, "scope_not_supported")
            )

        try:
            async with self._source() as connection, connection.transaction():
                await _prepare_transaction(
                    connection,
                    tenant_id=target.tenant_id,
                    subject_erasure=self._spec.needs_subject_erasure,
                )
                if not await _relation_exists(connection, self._spec.relation):
                    # Schema drift, not an empty table. Reported so it stays visible.
                    return StoreProof.unverifiable(error_code="relation_absent")

                for statement in plan.statements:
                    await connection.execute(statement, target.tenant_id, scope_target)

                residual = 0
                for query in plan.verifications:
                    value = await connection.fetchval(query, target.tenant_id, scope_target)
                    residual += int(value or 0)
        except Exception as exc:  # noqa: BLE001 - a store error becomes a verdict, never a crash
            return StoreProof.failed(error_code=_code_for_sqlstate(exc))

        # A non-zero residual is still reported as measured: `erasure._run_one` warns and
        # `StoreErasureState.proven` refuses to count it, so the request stays open. Honest either
        # way - this layer reports facts and never decides a request is finished.
        return StoreProof.proven(verified_at=_now(), residual_count=residual)


class RedisCacheEraser:
    """`erasure.StoreEraser` for `redis.cache`. TTL expiry alone is **not** erasure.

    The key shape is `core.cache.scoped_key`'s: `namespace:tenant:user:acl_version:corpus:suffix`.
    An erasure cannot know the ACL version or the user, so it deletes by the widest prefix it can
    prove - the tenant - and then counts that prefix. Over-deleting a cache costs a few misses;
    under-deleting it would keep answering questions about an erased document.
    """

    __slots__ = ("_keyspace",)

    def __init__(self, keyspace: RedisKeyspace) -> None:
        self._keyspace = keyspace

    async def erase(self, target: ErasureTarget) -> StoreProof:
        prefix = f"{target.tenant_id}:"
        try:
            await self._keyspace.delete_prefix(prefix)
            residual = int(await self._keyspace.count_prefix(prefix) or 0)
        except Exception as exc:  # noqa: BLE001
            return StoreProof.failed(error_code=_code_for_sqlstate(exc))
        return StoreProof.proven(verified_at=_now(), residual_count=residual)


class QueueReferenceEraser:
    """`erasure.StoreEraser` for `rabbitmq.queues`.

    A queued job resumes processing the moment a worker picks it up, so the referencing messages
    are discarded and their absence counted. The bus carries references only, so the risk here is
    continued processing, not content.
    """

    __slots__ = ("_queues",)

    def __init__(self, queues: QueueReferences) -> None:
        self._queues = queues

    async def erase(self, target: ErasureTarget) -> StoreProof:
        reference = _scope_target(target)
        if reference is None:
            return StoreProof.unverifiable(error_code="scope_not_supported")
        try:
            await self._queues.discard_references(tenant_id=target.tenant_id, reference=reference)
            residual = int(
                await self._queues.count_references(tenant_id=target.tenant_id, reference=reference)
                or 0
            )
        except Exception as exc:  # noqa: BLE001
            return StoreProof.failed(error_code=_code_for_sqlstate(exc))
        return StoreProof.proven(verified_at=_now(), residual_count=residual)


class NotProvisionedEraser:
    """`erasure.StoreEraser` for a store that is declared but **does not exist**.

    Reports `store_not_provisioned` - `unverifiable`, never `done` and never a zero residual - so
    the checklist shows the step as unimplemented rather than swept. The alternative, leaving the
    store unwired, is also fail-closed but says only "nobody wired this"; this says "there is
    nothing to wire, and that is a known gap". `stores.NOT_PROVISIONED` is the list, and
    `db/schema/{retention,erasure}.md` use the same words for the same rows.

    It is deliberately not a no-op that returns 0: a delete step for a store nobody writes is
    exactly the thing that could be reported satisfied without erasing anything.
    """

    __slots__ = ("_policy_id",)

    def __init__(self, policy_id: str) -> None:
        self._policy_id = policy_id

    async def erase(self, target: ErasureTarget) -> StoreProof:
        return StoreProof.unverifiable(error_code="store_not_provisioned")


def build_erasers(
    *,
    connection_source: ConnectionSource | None = None,
    redis_keyspace: RedisKeyspace | None = None,
    queue_references: QueueReferences | None = None,
    vector_points: VectorPoints | None = None,
    specs: Sequence[PostgresErasureSpec] = POSTGRES_SPECS,
) -> dict[str, Any]:
    """The `erasers` mapping `execute_sweep` takes, keyed by policy id.

    **Only stores this call can really serve appear.** An absent backend contributes nothing, so
    `erasure._eraser_for` finds no executor and `_run_one` returns `no_eraser_configured` ->
    `unverifiable`. That is the whole point: an unwired store must keep reporting unverifiable
    rather than being quietly skipped, and a partially wired deployment must not be able to close
    a request.
    """
    erasers: dict[str, Any] = {}
    # Independent of any backend: a store that does not exist is a fact, not a wiring question.
    for policy_id in sorted(NOT_PROVISIONED):
        erasers[policy_id] = NotProvisionedEraser(policy_id)
    if connection_source is not None:
        for spec in specs:
            erasers[spec.policy_id] = PostgresStoreEraser(spec, connection_source)
    if redis_keyspace is not None:
        erasers["redis.cache"] = RedisCacheEraser(redis_keyspace)
    if queue_references is not None:
        erasers["rabbitmq.queues"] = QueueReferenceEraser(queue_references)
    if vector_points is not None:
        erasers["qdrant.chunks"] = QdrantChunksEraser(vector_points)

    _log.info(
        "privacy.erasure.adapters_built",
        result_count=len(erasers),
        # The stores with no adapter, as a count. The orchestrator names them per request.
        dropped_count=len(unwired_stores(erasers)),
    )
    return erasers


def unwired_stores(erasers: Mapping[str, Any]) -> tuple[str, ...]:
    """Retention-table stores with no executor in this mapping. Reported, never hidden.

    Used by the operator readiness report and by the suite: it is the honest answer to "which
    stores would report `unverifiable` if a request arrived right now?".

    A *not provisioned* store is not listed here, because it does have an executor - one that
    reports `store_not_provisioned`. The two are different gaps and the readiness report should
    not conflate them: one needs wiring, the other needs building.
    """
    return tuple(store for store in ALL_STORES if store not in erasers)


def not_provisioned_stores() -> tuple[str, ...]:
    """Declared stores that do not exist. Never erased, never purged, never reported clean."""
    return tuple(store for store in ALL_STORES if store in NOT_PROVISIONED)


async def _prepare_transaction(
    connection: Connection, *, tenant_id: str, subject_erasure: bool
) -> None:
    """Tenant GUC, the art. 17 hatch, and the two timeouts - all transaction-local.

    The tenant id is bound, never interpolated: it reaches `set_config` as a parameter, so a
    malformed value cannot become SQL. RLS reads this GUC and denies by default without it. The
    two timeouts are integer constants from this module, so the f-strings carry no input - a
    `SET LOCAL` cannot take a bound parameter.

    **`true` is the whole point of the third argument to `set_config`.** It makes the setting
    transaction-local, so it dies at COMMIT or ROLLBACK and never travels with the connection
    back into the pool. A session-level hatch would let the next borrower of that connection
    delete event history for the rest of its life - which turns a narrow, audited exit into an
    ambient privilege and defeats the reason the trigger asks for a GUC at all. The span here is
    one store's statements inside one transaction, and it should not grow.

    The hatch is armed per store rather than for the whole sweep, for the same reason: a store
    whose statements reach no append-only trigger gets no hatch, so the blast radius of a future
    mistake in one spec stays inside that spec.
    """
    await connection.execute("SELECT set_config('docagent.tenant_id', $1, true)", tenant_id)
    await connection.execute(f"SET LOCAL statement_timeout = {int(STATEMENT_TIMEOUT_MS)}")
    await connection.execute(f"SET LOCAL lock_timeout = {int(LOCK_TIMEOUT_MS)}")
    if subject_erasure:
        # The art. 17 exit, deliberately NOT `docagent.retention_purge`: that one is bounded by
        # the row's own expiry, and a subject erasure may not wait for a retention window.
        await connection.execute("SELECT set_config('docagent.subject_erasure', 'on', true)")


async def _relation_exists(connection: Connection, relation: str) -> bool:
    """`to_regclass` rather than a failed statement: a missing table is a verdict, not an error."""
    return bool(await connection.fetchval("SELECT to_regclass($1) IS NOT NULL", relation))


def _scope_target(target: ErasureTarget) -> str | None:
    """The single bound target for this scope, or None where this layer has nothing to bind.

    A corpus-scoped request is not refused by omission: `build_erasers` serves document and
    subject scopes, and a corpus scope returns None so the store reports a named refusal and the
    request stays open.
    """
    if target.scope is RightsScope.DOCUMENT:
        return target.document_id
    if target.scope is RightsScope.SUBJECT:
        return target.subject_ref
    return None


def _now() -> datetime:
    """The proof's timestamp, read when the count was taken.

    `StoreErasureState.proven` requires a timestamp as well as a zero count, so a proof without
    one is not a proof.
    """
    return datetime.now(UTC)


__all__ = [
    "LOCK_TIMEOUT_MS",
    "POSTGRES_SPECS",
    "STATEMENT_TIMEOUT_MS",
    "Connection",
    "ConnectionSource",
    "ErasurePlan",
    "NotProvisionedEraser",
    "PostgresErasureSpec",
    "PostgresStoreEraser",
    "QueueReferenceEraser",
    "QueueReferences",
    "RedisCacheEraser",
    "RedisKeyspace",
    "build_erasers",
    "not_provisioned_stores",
    "unwired_stores",
]

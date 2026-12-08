"""The store adapters delete, prove, and refuse - and never report erased without proof.

`test_privacy_erasure_executor.py` covers the orchestrator with fake erasers; this module covers
the **real adapters** underneath it: the SQL specs, the refusal codes, the purge batching and the
KEK selection. Every assertion here is about a property the GDPR rules require, not about the
shape of a query string.

No test touches a real database, a real Redis, a real key or the process environment. The KEK
tests inject a fixed fake string through an `env` dict.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest

from app.core.secrets import SecretRef
from app.errors import ValidationFailed
from app.privacy.checklists import CHECKLISTS, _assert_unprovisioned_stays_unprovable
from app.privacy.erasure import ErasureTarget, execute_sweep
from app.privacy.erasure_stores import (
    POSTGRES_SPECS,
    ErasurePlan,
    NotProvisionedEraser,
    PostgresErasureSpec,
    PostgresStoreEraser,
    QueueReferenceEraser,
    RedisCacheEraser,
    build_erasers,
    not_provisioned_stores,
    unwired_stores,
)
from app.privacy.key_custody import (
    MASTER_KEY_REF_NAME,
    MIN_MASTER_KEY_CHARS,
    AesGcmKeyCustody,
    KeyCustodyUnavailable,
    ProviderKeyMaterial,
    RefusingKeyCustody,
)
from app.privacy.key_provisioning import (
    KekState,
    probe_master_key,
    select_key_custody,
)
from app.privacy.purge_job import run_purge
from app.privacy.purge_stores import (
    MAX_BATCH_ROWS,
    POSTGRES_PURGE_SPECS,
    PostgresPurgeSpec,
    PostgresStorePurger,
    RedisCachePurger,
    build_purgers,
    unpurged_stores,
)
from app.privacy.retention import ALL_STORES
from app.privacy.rights import open_request, store_proven
from app.privacy.schemas import (
    RequestState,
    RightsKind,
    RightsRequest,
    RightsScope,
    StoreAction,
    StoreErasureState,
    StoreState,
)
from app.privacy.stores import NOT_PROVISIONED, is_provisioned

NOW = datetime(2026, 1, 1, tzinfo=UTC)
TENANT = "00000000-0000-4000-8000-000000000001"
SUBJECT = "00000000-0000-4000-8000-000000000002"


def sync(fn: Callable[[], Coroutine[Any, Any, None]]) -> Callable[[], None]:
    """Run an async test on its own loop.

    The suite has no `pytest-asyncio`: the convention in `test_privacy_erasure_executor.py` is
    `asyncio.run(...)` inside a sync test. This keeps that convention while letting the body stay
    `async`, so no new dependency is introduced for a test-only concern.
    """

    @functools.wraps(fn)
    def wrapper() -> None:
        asyncio.run(fn())

    return wrapper


# ---------------------------------------------------------------------------------------------
# Fakes. A connection that records what it was asked and answers with scripted counts.
# ---------------------------------------------------------------------------------------------


class FakePgError(Exception):
    """Stands in for an asyncpg error: carries a `sqlstate` and a message we must never log."""

    def __init__(self, sqlstate: str) -> None:
        super().__init__("this message quotes a row and must never be logged")
        self.sqlstate = sqlstate


class FakeConnection:
    def __init__(
        self,
        *,
        counts: list[int] | None = None,
        relation_exists: bool = True,
        raise_on_execute: BaseException | None = None,
        delete_tag: str = "DELETE 3",
    ) -> None:
        self.counts = list(counts or [0])
        self.relation_exists = relation_exists
        self.raise_on_execute = raise_on_execute
        self.delete_tag = delete_tag
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.fetched: list[tuple[str, tuple[Any, ...]]] = []
        self.transactions = 0

    async def execute(self, query: str, *args: Any) -> Any:
        self.executed.append((query, args))
        if self.raise_on_execute is not None and "set_config" not in query and "SET " not in query:
            raise self.raise_on_execute
        return self.delete_tag

    async def fetchval(self, query: str, *args: Any) -> Any:
        self.fetched.append((query, args))
        if "to_regclass" in query:
            return self.relation_exists
        return self.counts.pop(0) if self.counts else 0

    def transaction(self) -> Any:
        self.transactions += 1
        return _NullCtx()


class _NullCtx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _ConnCtx:
    def __init__(self, connection: FakeConnection) -> None:
        self._connection = connection

    async def __aenter__(self) -> FakeConnection:
        return self._connection

    async def __aexit__(self, *exc: object) -> bool:
        return False


def source_for(connection: FakeConnection) -> Any:
    class _Source:
        def __call__(self) -> Any:
            return _ConnCtx(connection)

    return _Source()


class FakeKeyspace:
    def __init__(self, *, residual: int = 0, raises: BaseException | None = None) -> None:
        self.residual = residual
        self.raises = raises
        self.deleted: list[str] = []

    async def delete_prefix(self, prefix: str) -> int:
        if self.raises is not None:
            raise self.raises
        self.deleted.append(prefix)
        return 7

    async def count_prefix(self, prefix: str) -> int:
        return self.residual


class FakeQueues:
    def __init__(self, *, residual: int = 0) -> None:
        self.residual = residual
        self.discarded: list[str] = []

    async def discard_references(self, *, tenant_id: str, reference: str) -> int:
        self.discarded.append(reference)
        return 2

    async def count_references(self, *, tenant_id: str, reference: str) -> int:
        return self.residual


def doc_target(action: StoreAction = StoreAction.DELETE) -> ErasureTarget:
    return ErasureTarget(
        tenant_id=TENANT,
        request_id="req_1",
        scope=RightsScope.DOCUMENT,
        action=action,
        document_id="doc_1",
    )


def subject_target(action: StoreAction = StoreAction.PSEUDONYMISE) -> ErasureTarget:
    return ErasureTarget(
        tenant_id=TENANT,
        request_id="req_1",
        scope=RightsScope.SUBJECT,
        action=action,
        subject_ref=SUBJECT,
    )


def spec_for(policy_id: str) -> PostgresErasureSpec:
    return next(spec for spec in POSTGRES_SPECS if spec.policy_id == policy_id)


def purge_spec_for(policy_id: str) -> PostgresPurgeSpec:
    return next(spec for spec in POSTGRES_PURGE_SPECS if spec.policy_id == policy_id)


# ---------------------------------------------------------------------------------------------
# The proof contract
# ---------------------------------------------------------------------------------------------


@sync
async def test_zero_residual_is_a_proof_and_carries_a_timestamp() -> None:
    connection = FakeConnection(counts=[0])
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))

    proof = await eraser.erase(doc_target())

    assert proof.state is StoreState.DONE
    assert proof.residual_count == 0
    # Done is not enough: `StoreErasureState.proven` also demands a timestamp.
    assert proof.verified_at is not None


@sync
async def test_a_nonzero_residual_is_reported_as_measured_and_never_counts_as_proven() -> None:
    """The single most important property: a surviving row cannot close a request."""
    connection = FakeConnection(counts=[4])
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))

    proof = await eraser.erase(doc_target())

    assert proof.residual_count == 4
    state = open_request(
        RightsRequest(kind=RightsKind.ERASURE, scope=RightsScope.DOCUMENT, document_id="doc_1"),
        request_id="req_1",
        now=NOW,
    )
    entry = next(e for e in state.stores if e.store == "postgres.documents")
    assert not entry.model_copy(
        update={
            "state": proof.state,
            "verified_at": proof.verified_at,
            "proof_count": proof.residual_count,
        }
    ).proven


@sync
async def test_verification_runs_after_the_statements_in_one_transaction() -> None:
    connection = FakeConnection(counts=[0])
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))

    await eraser.erase(doc_target())

    assert connection.transactions == 1
    assert any("UPDATE documents" in q for q, _ in connection.executed)
    assert any("DELETE FROM documents" in q for q, _ in connection.executed)
    assert any("count(*)" in q for q, _ in connection.fetched)


@sync
async def test_a_residual_count_sums_every_verification_so_a_cascade_cannot_hide_rows() -> None:
    """`document_versions` also proves `document_blocks`, which has no policy id of its own."""
    connection = FakeConnection(counts=[0, 2])
    eraser = PostgresStoreEraser(spec_for("postgres.document_versions"), source_for(connection))

    proof = await eraser.erase(doc_target())

    assert proof.residual_count == 2


# ---------------------------------------------------------------------------------------------
# Refusals: every one keeps the request open, and none of them reads as a clean sweep
# ---------------------------------------------------------------------------------------------


@sync
async def test_an_absent_relation_is_unverifiable_not_an_empty_table() -> None:
    connection = FakeConnection(relation_exists=False)
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))

    proof = await eraser.erase(doc_target())

    assert proof.state is StoreState.UNVERIFIABLE
    assert proof.error_code == "relation_absent"
    assert proof.residual_count is None


@sync
async def test_upload_sessions_reports_relation_absent_because_no_migration_creates_it() -> None:
    """A retention-table store with no table must stay visible, not silently pass."""
    connection = FakeConnection()
    eraser = PostgresStoreEraser(spec_for("postgres.upload_sessions"), source_for(connection))

    proof = await eraser.erase(doc_target())

    assert proof.state is StoreState.UNVERIFIABLE
    assert proof.error_code == "relation_absent"


@sync
async def test_an_append_only_refusal_becomes_a_named_code_and_a_failure() -> None:
    """`run_events` cannot be deleted: the trigger raises and the store fails loudly."""
    connection = FakeConnection(raise_on_execute=FakePgError("P0001"))
    eraser = PostgresStoreEraser(spec_for("postgres.run_events"), source_for(connection))

    proof = await eraser.erase(doc_target())

    assert proof.state is StoreState.FAILED
    assert proof.error_code == "append_only_refused"


@sync
async def test_a_driver_message_never_reaches_the_verdict() -> None:
    connection = FakeConnection(raise_on_execute=FakePgError("23505"))
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))

    proof = await eraser.erase(doc_target())

    assert proof.error_code == "sqlstate_23505"
    assert "row" not in (proof.error_code or "")
    assert "quotes" not in (proof.error_code or "")


@sync
async def test_an_unsupported_scope_is_a_named_refusal_not_a_no_op() -> None:
    connection = FakeConnection()
    # The document owner would have to be reassigned to a service user the schema does not define.
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))

    proof = await eraser.erase(subject_target())

    assert proof.state is StoreState.UNVERIFIABLE
    assert proof.error_code == "service_user_undefined"
    # Nothing was executed: a refusal does not touch the database.
    assert connection.executed == []


@sync
async def test_a_corpus_scope_refuses_rather_than_erasing_a_whole_tenant() -> None:
    connection = FakeConnection()
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))
    target = ErasureTarget(
        tenant_id=TENANT, request_id="req_1", scope=RightsScope.CORPUS, action=StoreAction.DELETE
    )

    proof = await eraser.erase(target)

    assert proof.state is StoreState.UNVERIFIABLE
    assert connection.executed == []


# ---------------------------------------------------------------------------------------------
# Tenant scoping and the statement bounds
# ---------------------------------------------------------------------------------------------


@sync
async def test_the_tenant_guc_is_bound_and_every_statement_is_tenant_scoped() -> None:
    connection = FakeConnection(counts=[0])
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))

    await eraser.erase(doc_target())

    guc = [(q, a) for q, a in connection.executed if "docagent.tenant_id" in q]
    assert guc, "the tenant GUC must be set: RLS denies by default without it"
    # Bound, never interpolated.
    assert guc[0][1] == (TENANT,)
    for query, args in connection.executed:
        if "documents" in query:
            assert "tenant_id = $1::uuid" in query
            assert args[0] == TENANT


@sync
async def test_statement_and_lock_timeouts_are_set_for_every_erasure() -> None:
    connection = FakeConnection(counts=[0])
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))

    await eraser.erase(doc_target())

    assert any("statement_timeout" in q for q, _ in connection.executed)
    assert any("lock_timeout" in q for q, _ in connection.executed)


@sync
async def test_the_append_only_stores_set_the_article_17_exit_and_not_the_retention_one() -> None:
    """An art. 17 erasure uses the art. 17 hatch. This test used to assert the opposite.

    It asserted `docagent.retention_purge`, which pinned a real defect rather than a behaviour.
    `0014_lawful_delete_hatches` gives the journals two exits and only one of them is lawful
    here: `retention_purge` is bounded by the row's own `expires_at`, `subject_erasure` is not,
    because art. 17 outranks a retention ceiling.

    The old reasoning was that the bound could not bite yet because the journals had no expiry
    column. Measured against the live schema, that is false: `agui_event_journal.expires_at` is a
    **generated** column (`occurred_at` + 7 days) and `0007` passes it as `expiry_column`, so
    every live row is inside its window by construction. On a fresh row:

        DELETE + docagent.retention_purge  -> ERROR: row is still inside its retention window
        DELETE + docagent.subject_erasure  -> 0 rows left
        DELETE FROM documents + retention_purge -> refused through the cascade, same reason

    Both directions are asserted, so neither re-arming the retention hatch nor dropping the
    art. 17 one can pass. The `true` third argument is asserted too: a session-level hatch would
    outlive the transaction and return to the pool with the connection.
    """
    connection = FakeConnection(counts=[0])
    eraser = PostgresStoreEraser(spec_for("postgres.run_events"), source_for(connection))

    await eraser.erase(doc_target())

    statements = [q for q, _ in connection.executed]
    assert any("docagent.subject_erasure" in q and "true" in q for q in statements)
    assert not any("docagent.retention_purge" in q for q in statements)


@sync
async def test_erasing_a_document_arms_the_hatch_its_cascade_will_need() -> None:
    """`DELETE FROM documents` fires no trigger of its own; its cascade fires two.

    `documents -> jobs -> runs -> {run_events, agui_event_journal}` is `ON DELETE CASCADE`
    throughout (`confdeltype = 'c'` on all four, read from `pg_constraint`), and a row trigger
    fires on a cascaded delete. So the store whose erasure matters most is the one whose own
    statement looks innocent, and it had no hatch armed at all.
    """
    connection = FakeConnection(counts=[0, 0])
    eraser = PostgresStoreEraser(spec_for("postgres.documents"), source_for(connection))

    await eraser.erase(doc_target())

    assert any("docagent.subject_erasure" in q for q, _ in connection.executed)


@sync
async def test_the_audit_journal_is_never_deleted_on_a_subject_request() -> None:
    """12 months under the legal-obligation basis: the link is broken, the journal is kept."""
    connection = FakeConnection(counts=[0, 0])
    eraser = PostgresStoreEraser(spec_for("postgres.audit_journal"), source_for(connection))

    await eraser.erase(subject_target())

    statements = [q for q, _ in connection.executed]
    assert not any("DELETE FROM audit_log" in q for q in statements)
    assert any("UPDATE users" in q for q in statements)
    # The anonymised address is synthetic and unroutable.
    assert any("@invalid.local" in q for q in statements)


@sync
async def test_the_document_scoped_audit_plan_mutates_nothing_and_still_proves() -> None:
    connection = FakeConnection(counts=[0])
    eraser = PostgresStoreEraser(spec_for("postgres.audit_journal"), source_for(connection))

    proof = await eraser.erase(doc_target())

    assert proof.residual_count == 0
    # Only the preamble and the count: no write at all.
    assert not any("UPDATE" in q or "DELETE" in q for q, _ in connection.executed)


# ---------------------------------------------------------------------------------------------
# Redis and the queue
# ---------------------------------------------------------------------------------------------


@sync
async def test_redis_erasure_deletes_by_tenant_prefix_and_counts_the_proof() -> None:
    keyspace = FakeKeyspace(residual=0)

    proof = await RedisCacheEraser(keyspace).erase(doc_target())

    assert proof.residual_count == 0
    assert keyspace.deleted == [f"{TENANT}:"]


@sync
async def test_a_surviving_cache_key_is_not_a_proof() -> None:
    proof = await RedisCacheEraser(FakeKeyspace(residual=3)).erase(doc_target())
    assert proof.residual_count == 3


@sync
async def test_a_redis_failure_is_a_failed_store_not_a_crash() -> None:
    proof = await RedisCacheEraser(FakeKeyspace(raises=RuntimeError("boom"))).erase(doc_target())
    assert proof.state is StoreState.FAILED
    assert proof.error_code == "runtimeerror"


@sync
async def test_queue_references_are_discarded_and_counted() -> None:
    queues = FakeQueues(residual=0)

    proof = await QueueReferenceEraser(queues).erase(doc_target())

    assert proof.residual_count == 0
    assert queues.discarded == ["doc_1"]


# ---------------------------------------------------------------------------------------------
# build_erasers: an absent backend must never read as a clean sweep
# ---------------------------------------------------------------------------------------------


def test_no_backend_means_no_eraser_at_all() -> None:
    """With nothing wired, every store is unwired, so a request proves nothing was erased."""
    erasers = build_erasers()

    assert erasers == {}
    assert set(unwired_stores(erasers)) == set(ALL_STORES)


def test_unwired_stores_names_every_store_with_no_adapter() -> None:
    assert set(unwired_stores({})) == set(ALL_STORES)


def test_wiring_postgres_only_leaves_the_other_stores_unwired() -> None:
    erasers = build_erasers(connection_source=source_for(FakeConnection()))

    assert "postgres.documents" in erasers
    # Objects, Qdrant, backups, the provider, logs, tinyauth: all still unwired and loud.
    unwired = unwired_stores(erasers)
    assert "objects.versity_gw" in unwired
    assert "qdrant.chunks" in unwired
    assert "backups.rolling" in unwired


@sync
async def test_a_partially_wired_deployment_cannot_complete_a_request() -> None:
    """The fail-closed property, end to end through the real orchestrator."""
    state = open_request(
        RightsRequest(kind=RightsKind.ERASURE, scope=RightsScope.DOCUMENT, document_id="doc_1"),
        request_id="req_1",
        now=NOW,
    )

    outcome = await execute_sweep(
        state,
        tenant_id=TENANT,
        scope=RightsScope.DOCUMENT,
        document_id="doc_1",
        subject_ref=None,
        erasers=build_erasers(connection_source=source_for(FakeConnection(counts=[0] * 40))),
        register=None,
        repository=None,
        now=NOW,
        correlation_id="corr_1",
    )

    assert not outcome.complete
    assert outcome.state.state is not RequestState.COMPLETED
    # Access stays blocked while anything is unproven.
    assert outcome.state.access_blocked
    assert outcome.unproven


# ---------------------------------------------------------------------------------------------
# Purge adapters
# ---------------------------------------------------------------------------------------------


def test_a_purge_predicate_must_be_tenant_scoped() -> None:
    with pytest.raises(ValidationFailed):
        PostgresPurgeSpec(
            policy_id="postgres.documents",
            relation="documents",
            expired_predicate="created_at < $2",
        )


def test_a_purge_predicate_may_only_bind_the_tenant_and_the_cutoff() -> None:
    with pytest.raises(ValidationFailed):
        PostgresPurgeSpec(
            policy_id="postgres.documents",
            relation="documents",
            expired_predicate="tenant_id = $1::uuid AND created_at < $2 AND corpus_id = $3",
        )


def test_a_batch_is_bounded_however_large_the_caller_asks() -> None:
    statement = purge_spec_for("postgres.documents").delete_statement(10**9)

    assert f"LIMIT {MAX_BATCH_ROWS}" in statement
    # A batch is always a bounded sub-select, never a bare DELETE over the predicate.
    assert "ctid IN (SELECT ctid" in statement


def test_the_audit_purge_is_driven_by_expires_at_so_the_trigger_cannot_refuse_it() -> None:
    spec = purge_spec_for("postgres.audit_journal")

    assert "expires_at <= now()" in spec.expired_predicate
    # No cutoff bind: a future `expires_at` would be refused by `audit_log_immutable`.
    assert not spec.binds_cutoff


@sync
async def test_a_purge_batch_reports_what_it_deleted_and_holds_no_cursor() -> None:
    connection = FakeConnection(delete_tag="DELETE 12")
    purger = PostgresStorePurger(purge_spec_for("postgres.documents"), source_for(connection))

    batch = await purger.purge_batch(tenant_id=TENANT, older_than=NOW, limit=500, cursor=None)

    assert batch.purged == 12
    # A cursor that quoted a purged row would be a leak.
    assert batch.cursor is None


@sync
async def test_an_unparseable_command_tag_counts_as_zero_rather_than_a_guess() -> None:
    connection = FakeConnection(delete_tag="DELETE")

    batch = await PostgresStorePurger(
        purge_spec_for("postgres.documents"), source_for(connection)
    ).purge_batch(tenant_id=TENANT, older_than=NOW, limit=10, cursor=None)

    assert batch.purged == 0
    assert batch.exhausted


@sync
async def test_count_expired_is_the_purge_proof() -> None:
    connection = FakeConnection(counts=[5])

    remaining = await PostgresStorePurger(
        purge_spec_for("postgres.documents"), source_for(connection)
    ).count_expired(tenant_id=TENANT, older_than=NOW)

    assert remaining == 5


@sync
async def test_an_absent_relation_purges_nothing_and_claims_nothing() -> None:
    connection = FakeConnection(relation_exists=False)
    purger = PostgresStorePurger(purge_spec_for("postgres.documents"), source_for(connection))

    batch = await purger.purge_batch(tenant_id=TENANT, older_than=NOW, limit=10, cursor=None)

    assert batch.purged == 0
    assert batch.exhausted
    assert await purger.count_expired(tenant_id=TENANT, older_than=NOW) == 0


@sync
async def test_an_unverified_purge_alerts_the_operator() -> None:
    """A sweep that leaves expired rows must page someone; a quiet skip is the worst outcome."""
    connection = FakeConnection(counts=[9], delete_tag="DELETE 0")

    record = await run_purge(
        tenant_id=TENANT,
        purgers={
            "postgres.documents": PostgresStorePurger(
                purge_spec_for("postgres.documents"), source_for(connection)
            )
        },
        repository=None,
        now=NOW,
        purge_run_id="purge_1",
        correlation_id="corr_1",
        stores=["postgres.documents"],
    )

    assert record.alerting_stores == ("postgres.documents",)


def test_stores_with_no_purger_are_reported_as_unenforced() -> None:
    assert build_purgers() == {}
    assert "postgres.documents" in unpurged_stores({})


@sync
async def test_redis_purge_proves_the_ttl_cap_holds() -> None:
    purger = RedisCachePurger(FakeKeyspace(residual=0))

    batch = await purger.purge_batch(tenant_id=TENANT, older_than=NOW, limit=100, cursor=None)

    assert batch.exhausted
    assert await purger.count_expired(tenant_id=TENANT, older_than=NOW) == 0


# ---------------------------------------------------------------------------------------------
# Spec hygiene
# ---------------------------------------------------------------------------------------------


def test_every_erasure_spec_is_in_the_retention_table() -> None:
    for spec in POSTGRES_SPECS:
        assert spec.policy_id in ALL_STORES


def test_every_purge_spec_is_in_the_retention_table() -> None:
    for spec in POSTGRES_PURGE_SPECS:
        assert spec.policy_id in ALL_STORES


def test_a_plan_without_a_verification_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        ErasurePlan(statements=("DELETE FROM documents",), verifications=())


def test_a_verification_that_is_not_a_count_is_refused() -> None:
    """The same rule `erasure_register` enforces: a proof that returns rows could leak them."""
    with pytest.raises(ValidationFailed):
        ErasurePlan(statements=(), verifications=("SELECT * FROM documents",))


def test_no_spec_declares_a_scope_both_planned_and_refused() -> None:
    for spec in POSTGRES_SPECS:
        assert not (set(spec.plans) & set(spec.refusals))


# ---------------------------------------------------------------------------------------------
# "Not provisioned" — a declared store that does not exist (handoff.md W4-2 / W8-6)
# ---------------------------------------------------------------------------------------------


def test_no_phantom_store_is_declared_today() -> None:
    """The resting state: every declared store exists. `langgraph.checkpoints` was the last
    phantom and its four rows were removed rather than relabelled."""
    assert NOT_PROVISIONED == frozenset()
    assert not_provisioned_stores() == ()
    assert "langgraph.checkpoints" not in ALL_STORES
    # The counts the three vocabularies settle on after the removal.
    # 20 since `0018_run_outputs`: report_versions, findings and run_analyses each became a
    # policy unit of their own when the tables they name were created.
    # 21 since `0022_export_artifacts`: rendered exports moved into PostgreSQL, where an erasure
    # can be proven.
    # 22 since `0024_assistant_messages`: assistant chat turns, erased by document and subject.
    assert len(ALL_STORES) == 22


def test_is_provisioned_fails_closed_on_an_unknown_store() -> None:
    with pytest.raises(ValidationFailed):
        is_provisioned("postgres.invented")


def test_every_declared_store_is_provisioned() -> None:
    for store in ALL_STORES:
        assert is_provisioned(store)


@sync
async def test_the_not_provisioned_eraser_can_never_report_a_clean_sweep() -> None:
    """Kept for the next phantom store: unverifiable, no timestamp, no residual count."""
    proof = await NotProvisionedEraser("postgres.someday").erase(doc_target())

    assert proof.state is StoreState.UNVERIFIABLE
    assert proof.error_code == "store_not_provisioned"
    assert proof.residual_count is None
    assert proof.verified_at is None


@sync
async def test_a_not_provisioned_store_would_block_every_right_it_is_listed_on() -> None:
    """Why the rows were removed rather than marked: the step can never be discharged.

    Asserted against `store_proven` for all six rights, so the cost of re-adding a phantom store
    is visible in the suite rather than discovered in a missed art. 15 deadline.
    """
    proof = await NotProvisionedEraser("postgres.documents").erase(doc_target())
    entry = StoreErasureState(
        store="postgres.documents",
        action=StoreAction.DELETE,
        state=proof.state,
        verified_at=proof.verified_at,
        proof_count=proof.residual_count,
    )

    for kind in RightsKind:
        assert not store_proven(kind, entry), kind.value


def test_not_applicable_is_refused_for_an_unprovisioned_store_on_a_mutating_right() -> None:
    """The durable guard: `not-applicable` would be proven on `done` alone."""
    assert _assert_unprovisioned_stays_unprovable() is None  # holds today

    poisoned = dict(CHECKLISTS)
    poisoned[RightsKind.ERASURE] = (("postgres.phantom", StoreAction.NOT_APPLICABLE),)
    with (
        patch("app.privacy.checklists.NOT_PROVISIONED", frozenset({"postgres.phantom"})),
        patch.dict("app.privacy.checklists.CHECKLISTS", poisoned, clear=True),
        pytest.raises(ValidationFailed),
    ):
        _assert_unprovisioned_stays_unprovable()


def test_the_guard_allows_not_applicable_on_a_read_side_right() -> None:
    """Read-side proof ignores the action and still demands a timed, counted result."""
    poisoned = dict(CHECKLISTS)
    poisoned[RightsKind.ACCESS] = (("postgres.phantom", StoreAction.NOT_APPLICABLE),)
    with (
        patch("app.privacy.checklists.NOT_PROVISIONED", frozenset({"postgres.phantom"})),
        patch.dict("app.privacy.checklists.CHECKLISTS", poisoned, clear=True),
    ):
        assert _assert_unprovisioned_stays_unprovable() is None


def test_not_applicable_on_a_mutating_right_would_prove_itself_without_evidence() -> None:
    """Why the guard above exists, asserted directly against `store_proven`."""
    entry = StoreErasureState(
        store="postgres.documents",
        action=StoreAction.NOT_APPLICABLE,
        state=StoreState.DONE,
        verified_at=None,
        proof_count=None,
    )

    # No timestamp, no count - and still "proven" on a mutating right. That is the trap.
    assert store_proven(RightsKind.ERASURE, entry)
    # The same entry declared `delete` is correctly not proven.
    assert not store_proven(
        RightsKind.ERASURE, entry.model_copy(update={"action": StoreAction.DELETE})
    )


def test_stores_with_no_purge_spec_are_counted_as_unenforced() -> None:
    """A purger returning "0 expired" for a store it cannot sweep would look like enforcement."""
    purgers = build_purgers(connection_source=source_for(FakeConnection()))

    # Nine stores have no Postgres purge spec; they must show as un-enforced, not as clean.
    assert "objects.versity_gw" in unpurged_stores(purgers)
    assert "qdrant.chunks" in unpurged_stores(purgers)


# ---------------------------------------------------------------------------------------------
# KEK provisioning. No real key, ever - the suite injects a fixed fake through `env`.
# ---------------------------------------------------------------------------------------------

# A fixed, obviously fake string of the minimum length. Not a key, and never from `os.environ`.
FAKE_KEK = "f" * MIN_MASTER_KEY_CHARS
SHORT_KEK = "f" * (MIN_MASTER_KEY_CHARS - 1)


def test_an_absent_kek_keeps_the_refusing_backend() -> None:
    decision = select_key_custody(SecretRef(MASTER_KEY_REF_NAME), {})

    assert isinstance(decision.backend, RefusingKeyCustody)
    assert decision.state is KekState.ABSENT
    assert decision.reason_code == "master_key_unavailable"
    assert not decision.seals


def test_a_short_kek_refuses_and_never_falls_back_to_a_weaker_cipher() -> None:
    decision = select_key_custody(SecretRef(MASTER_KEY_REF_NAME), {MASTER_KEY_REF_NAME: SHORT_KEK})

    assert isinstance(decision.backend, RefusingKeyCustody)
    assert decision.reason_code == "master_key_too_short"
    assert not decision.seals


def test_a_provisioned_kek_enables_the_real_cipher() -> None:
    decision = select_key_custody(SecretRef(MASTER_KEY_REF_NAME), {MASTER_KEY_REF_NAME: FAKE_KEK})

    assert isinstance(decision.backend, AesGcmKeyCustody)
    assert decision.state is KekState.USABLE
    assert decision.reason_code == "sealing_available"
    assert decision.seals


def test_the_refusing_backend_still_refuses_to_seal() -> None:
    decision = select_key_custody(SecretRef(MASTER_KEY_REF_NAME), {})

    with pytest.raises(KeyCustodyUnavailable) as caught:
        decision.backend.seal(
            ProviderKeyMaterial("not-a-real-key"),
            tenant_id="t1",
            provider_id="p1",
            key_version=1,
            now=NOW,
        )

    assert "not-a-real-key" not in str(caught.value)


def test_a_provisioned_backend_seals_and_unseals_without_exposing_material() -> None:
    decision = select_key_custody(SecretRef(MASTER_KEY_REF_NAME), {MASTER_KEY_REF_NAME: FAKE_KEK})

    sealed = decision.backend.seal(
        ProviderKeyMaterial("synthetic-value"),
        tenant_id="t1",
        provider_id="p1",
        key_version=1,
        now=NOW,
    )

    assert b"synthetic-value" not in sealed.ciphertext
    assert "synthetic-value" not in repr(sealed)
    opened = decision.backend.unseal(sealed, tenant_id="t1", provider_id="p1", now=NOW)
    assert opened.reveal() == "synthetic-value"


def test_a_sealed_blob_lifted_into_another_tenant_is_refused() -> None:
    decision = select_key_custody(SecretRef(MASTER_KEY_REF_NAME), {MASTER_KEY_REF_NAME: FAKE_KEK})
    sealed = decision.backend.seal(
        ProviderKeyMaterial("synthetic-value"),
        tenant_id="t1",
        provider_id="p1",
        key_version=1,
        now=NOW,
    )

    with pytest.raises(KeyCustodyUnavailable):
        decision.backend.unseal(sealed, tenant_id="t2", provider_id="p1", now=NOW)


def test_probe_reports_a_state_and_never_the_key_or_its_length() -> None:
    assert probe_master_key(SecretRef(MASTER_KEY_REF_NAME), {}) is KekState.ABSENT
    assert (
        probe_master_key(SecretRef(MASTER_KEY_REF_NAME), {MASTER_KEY_REF_NAME: FAKE_KEK})
        is KekState.USABLE
    )
    # The state is an enum: there is no accessor that could return the value or its length.
    assert set(KekState) == {KekState.USABLE, KekState.ABSENT, KekState.TOO_SHORT}


def test_no_decision_repr_ever_carries_key_material() -> None:
    decision = select_key_custody(SecretRef(MASTER_KEY_REF_NAME), {MASTER_KEY_REF_NAME: FAKE_KEK})

    rendered = f"{decision!r} {decision!s}"

    assert FAKE_KEK not in rendered
    # The NAME is safe to show, and is what an operator needs.
    assert MASTER_KEY_REF_NAME in rendered

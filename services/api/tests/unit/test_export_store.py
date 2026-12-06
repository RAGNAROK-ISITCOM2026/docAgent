"""`PostgresExportStore` (`export_artifacts`, migration 0022) against a scripted connection.

Pinned: the tenant GUC is bound before every statement and the tenant is the first bind of each
one; a claim that lands no row reads the row back to tell a live lease from a settled export; the
same bytes stored twice are acknowledged and different bytes refused; a settled export also
settles its job row; a row from another tenant raises rather than being returned.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from docagent_shared.errors import TenantIsolationError

from app.composition import PostgresExportStore
from app.errors import Conflict

TENANT = "00000000-0000-0000-0000-00000000000a"
OTHER = "00000000-0000-0000-0000-00000000000b"
EXPORT = "job-0123456789abcdef"
HASH = "sha256:" + "c" * 64


class ScriptedConnection:
    """Answers each `fetch` with the next scripted row list; records every statement."""

    def __init__(self, answers: Iterable[list[dict[str, Any]]] = ()) -> None:
        self.answers = list(answers)
        self.statements: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, *args: Any) -> None:
        self.statements.append((query, args))

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        self.statements.append((query, args))
        return self.answers.pop(0) if self.answers else []

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield self


class ScriptedPool:
    def __init__(self, connection: ScriptedConnection) -> None:
        self.connection = connection

    @asynccontextmanager
    async def acquire(self) -> Any:
        yield self.connection


def _store(*answers: list[dict[str, Any]]) -> tuple[PostgresExportStore, ScriptedConnection]:
    connection = ScriptedConnection(answers)
    return PostgresExportStore(ScriptedPool(connection)), connection


def _row(state: str, **overrides: Any) -> dict[str, Any]:
    return {
        "tenant_id": TENANT,
        "export_id": EXPORT,
        "state": state,
        "failure_code": None,
        "content_hash": None,
        **overrides,
    }


def _bound(connection: ScriptedConnection) -> list[tuple[Any, ...]]:
    """The binds of every data statement, i.e. everything after the tenant GUC."""
    return [
        args
        for query, args in connection.statements
        if "export_artifacts" in query or "UPDATE jobs" in query
    ]


def test_every_statement_binds_the_tenant_first_after_the_guc() -> None:
    store, connection = _store([{"tenant_id": TENANT}])

    asyncio.run(
        store.insert_requested(
            tenant_id=TENANT,
            export_id=EXPORT,
            run_id="run-1",
            format="pdf",
            locale="fr",
            correlation_id="cid-0123456789abcdef",
            requested_by="user-1",
            requested_roles=["editor"],
            acl_version="1",
            corpus_id="default",
        )
    )

    assert connection.statements[0][1] == (TENANT,)
    assert all(args[0] == TENANT for args in _bound(connection))


def test_a_duplicate_request_is_a_conflict() -> None:
    store, _ = _store([])

    with pytest.raises(Conflict):
        asyncio.run(
            store.insert_requested(
                tenant_id=TENANT,
                export_id=EXPORT,
                run_id="run-1",
                format="pdf",
                locale="fr",
                correlation_id="cid-0123456789abcdef",
                requested_by="user-1",
                requested_roles=[],
                acl_version="1",
                corpus_id="default",
            )
        )


@pytest.mark.parametrize(
    ("answers", "verdict"),
    [
        ([[{"tenant_id": TENANT}]], "claimed"),
        ([[], [_row("running")]], "leased"),
        ([[], [_row("succeeded")]], "settled"),
        ([[], [_row("failed", failure_code="export_failed")]], "settled"),
        ([[], []], "unknown"),
    ],
    ids=["free", "leased", "succeeded", "failed", "unknown"],
)
def test_a_claim_tells_a_live_lease_from_a_settled_or_unknown_export(
    answers: list[list[dict[str, Any]]], verdict: str
) -> None:
    store, connection = _store(*answers)

    outcome = asyncio.run(
        store.claim(tenant_id=TENANT, export_id=EXPORT, attempt=1, holder="worker-export")
    )

    assert outcome == verdict
    assert all(args[0] == TENANT for args in _bound(connection))


def _put(store: PostgresExportStore, content_hash: str = HASH) -> str:
    return asyncio.run(
        store.put_artifact(
            tenant_id=TENANT,
            export_id=EXPORT,
            manifest={"run_id": "run-1"},
            content=b"%PDF",
            media_type="application/pdf",
            byte_size=4,
            content_hash=content_hash,
        )
    )


def test_the_artefact_is_stored_once_and_never_overwritten() -> None:
    assert _put(_store([{"tenant_id": TENANT}])[0]) == "stored"
    assert _put(_store([], [_row("running", content_hash=HASH)])[0]) == "same"
    assert _put(_store([], [_row("running", content_hash="sha256:" + "d" * 64)])[0]) == "conflict"
    assert _put(_store([], [])[0]) == "unknown"


def test_a_settled_export_settles_its_job_row_too() -> None:
    store, connection = _store([{"tenant_id": TENANT}])

    settled = asyncio.run(
        store.finish(tenant_id=TENANT, export_id=EXPORT, failed=True, failure_code="export_failed")
    )

    assert settled is True
    job = [args for query, args in connection.statements if "UPDATE jobs" in query]
    assert job == [(TENANT, EXPORT, True, "export_failed")]


def test_finishing_twice_is_idempotent_and_success_without_bytes_is_refused() -> None:
    assert (
        asyncio.run(
            _store([], [_row("succeeded")])[0].finish(
                tenant_id=TENANT, export_id=EXPORT, failed=False, failure_code=None
            )
        )
        is True
    )
    with pytest.raises(Conflict):
        asyncio.run(
            _store([], [_row("running")])[0].finish(
                tenant_id=TENANT, export_id=EXPORT, failed=False, failure_code=None
            )
        )


def test_a_row_from_another_tenant_raises() -> None:
    store, _ = _store([_row("queued", tenant_id=OTHER)])

    with pytest.raises(TenantIsolationError):
        asyncio.run(store.snapshot(filters={"tenant_id": TENANT, "export_id": EXPORT}))


def test_an_unscoped_read_is_refused_before_any_statement() -> None:
    store, connection = _store()

    with pytest.raises(TenantIsolationError):
        asyncio.run(store.status_of(filters={"export_id": EXPORT}))
    assert connection.statements == []


def test_the_requester_is_recorded_by_the_uuid_a_subject_erasure_binds() -> None:
    """A subject erasure binds `users.user_id`; `requested_by` is the forwarded name.

    A plan on `requested_by` compared a uuid to a name, deleted nothing and proved a zero
    residual, so the request read as erased while the requester's exports remained.
    """
    from app.composition import _INSERT_EXPORT
    from app.privacy.erasure_stores import POSTGRES_SPECS
    from app.privacy.schemas import RightsScope

    assert "requested_by_user_id" in _INSERT_EXPORT
    assert "u.external_subject = $7" in _INSERT_EXPORT
    spec = next(s for s in POSTGRES_SPECS if s.policy_id == "postgres.export_artifacts")
    plan = spec.plans[RightsScope.SUBJECT]
    for query in (*plan.statements, *plan.verifications):
        assert "requested_by_user_id = $2::uuid" in query
        assert "requested_by =" not in query


@pytest.mark.parametrize(
    ("state", "failure_code", "status"),
    [
        ("queued", None, "pending"),
        ("running", None, "pending"),
        ("failed", "export_failed", "failed"),
        # The code the worker settles an Arabic PDF with (`RendererUnavailableError.code`).
        ("failed", "export_renderer_unavailable", "renderer_unavailable"),
        ("succeeded", None, None),
    ],
)
def test_status_speaks_the_download_routes_vocabulary(
    state: str, failure_code: str | None, status: str | None
) -> None:
    store, _ = _store([_row(state, failure_code=failure_code)])

    assert (
        asyncio.run(store.status_of(filters={"tenant_id": TENANT, "export_id": EXPORT})) == status
    )


def test_a_stored_artefact_reads_back_with_its_manifest() -> None:
    store, _ = _store(
        [{"tenant_id": TENANT, "manifest": '{"run_id": "run-1"}', "content": b"%PDF"}]
    )

    stored = asyncio.run(store.get(filters={"tenant_id": TENANT, "export_id": EXPORT}))

    assert stored is not None
    assert stored.manifest == {"run_id": "run-1"}
    assert stored.content == b"%PDF"
    assert asyncio.run(_store()[0].get(filters={"tenant_id": TENANT, "export_id": EXPORT})) is None


def test_withdrawing_a_request_binds_the_tenant() -> None:
    store, connection = _store()

    asyncio.run(store.delete_requested(tenant_id=TENANT, export_id=EXPORT))

    assert connection.statements[-1][1] == (TENANT, EXPORT)
    assert "state = 'queued'" in connection.statements[-1][0]

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from docagent_shared import TenantIsolationError

from app.errors import Conflict
from app.privacy.rights import open_request
from app.privacy.rights_repository import PostgresRightsRepository
from app.privacy.schemas import RightsKind, RightsRequest, RightsScope, StoreState

TENANT = "00000000-0000-4000-8000-000000000001"
OTHER_TENANT = "00000000-0000-4000-8000-000000000002"
NOW = datetime(2026, 1, 1, tzinfo=UTC)
REQUEST_ID = "req-1234567890abcdef1234567890abcdef"


class FakeConnection:
    def __init__(
        self,
        *,
        fetchrow_results: list[dict[str, Any] | None] | None = None,
        fetch_results: list[dict[str, Any]] | None = None,
    ) -> None:
        self.fetchrow_results = list(fetchrow_results or [])
        self.fetch_results = list(fetch_results or [])
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        self.calls.append((query, args))
        return self.fetchrow_results.pop(0)

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        self.calls.append((query, args))
        return self.fetch_results

    async def execute(self, query: str, *args: Any) -> str:
        self.calls.append((query, args))
        return "INSERT 0 1"


class FakeSource:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection
        self.tenants: list[str] = []

    def __call__(self, tenant_id: str) -> FakeSource:
        self.tenants.append(tenant_id)
        return self

    async def __aenter__(self) -> FakeConnection:
        return self.connection

    async def __aexit__(self, *_: object) -> None:
        return None


def opened_request(
    *,
    scope: RightsScope = RightsScope.DOCUMENT,
    document_id: str | None = "doc-1",
    subject_ref: str | None = None,
):
    return open_request(
        RightsRequest(
            kind=RightsKind.ERASURE,
            scope=scope,
            document_id=document_id,
            subject_ref=subject_ref,
        ),
        request_id=REQUEST_ID,
        now=NOW,
    )


def test_document_request_is_saved_as_received_with_pending_steps() -> None:
    connection = FakeConnection(
        fetchrow_results=[
            {
                "tenant_id": TENANT,
                "request_id": REQUEST_ID,
                "request_type": "erasure",
                "request_scope": "document",
                "target_document_id": "doc-1",
                "subject_reference": None,
            }
        ]
    )
    source = FakeSource(connection)
    repository = PostgresRightsRepository(source)
    state = opened_request()

    asyncio.run(
        repository.save_request(
            tenant_id=TENANT,
            state=state,
            document_id="doc-1",
            scope="document",
            subject_ref=None,
            correlation_id="corr-12345678",
        )
    )

    insert_query, insert_args = connection.calls[0]
    assert "state, subject_reference" in insert_query
    assert "'received'" in insert_query
    assert "identity_verified" in insert_query
    assert insert_args == (
        TENANT,
        REQUEST_ID,
        "erasure",
        None,
        NOW,
        "corr-12345678",
        "document",
        "doc-1",
    )
    step_calls = connection.calls[1:]
    assert len(step_calls) == len(state.stores)
    assert all("rights_request_steps" in query for query, _ in step_calls)
    assert all(args[0] == TENANT and args[1] == REQUEST_ID for _, args in step_calls)
    assert all(
        args[4] in {"delete", "anonymise", "pseudonymise", "not_applicable", "replay_on_restore"}
        for _, args in step_calls
    )
    assert source.tenants == [TENANT]


def test_subject_scope_requires_a_subject_reference_before_persistence() -> None:
    repository = PostgresRightsRepository(FakeSource(FakeConnection()))
    state = opened_request(
        scope=RightsScope.SUBJECT,
        document_id=None,
        subject_ref="subject-1",
    )

    with pytest.raises(Conflict):
        asyncio.run(
            repository.save_request(
                tenant_id=TENANT,
                state=state,
                document_id=None,
                scope="subject",
                subject_ref=None,
                correlation_id="corr-12345678",
            )
        )


def test_corpus_scope_is_stored_tenant_wide_without_fabricated_document_id() -> None:
    connection = FakeConnection(
        fetchrow_results=[
            {
                "tenant_id": TENANT,
                "request_id": REQUEST_ID,
                "request_type": "erasure",
                "request_scope": "corpus",
                "target_document_id": None,
                "subject_reference": None,
            }
        ]
    )
    state = opened_request(scope=RightsScope.CORPUS, document_id=None)

    asyncio.run(
        PostgresRightsRepository(FakeSource(connection)).save_request(
            tenant_id=TENANT,
            state=state,
            document_id=None,
            scope="corpus",
            subject_ref=None,
            correlation_id="corr-12345678",
        )
    )

    assert connection.calls[0][1][6:] == ("corpus", None)


def test_read_rechecks_tenant_and_reconstructs_pending_state() -> None:
    rows = [
        {
            "tenant_id": TENANT,
            "request_id": REQUEST_ID,
            "request_type": "erasure",
            "request_scope": "document",
            "target_document_id": "doc-1",
            "received_at": NOW,
            "due_at": NOW + timedelta(days=30),
            "request_state": "received",
            "store": "postgres.documents",
            "action": "delete",
            "store_state": "pending",
            "verified_at": None,
            "verification_result_count": None,
        }
    ]
    connection = FakeConnection(fetch_results=rows)
    repository = PostgresRightsRepository(FakeSource(connection))

    state = asyncio.run(repository.get(filters={"tenant_id": TENANT, "request_id": REQUEST_ID}))

    query, args = connection.calls[0]
    assert "r.tenant_id = $1::uuid" in query
    assert args == (TENANT, REQUEST_ID)
    assert state is not None
    assert state.state.value == "open"
    assert state.stores[0].state is StoreState.PENDING

    foreign = FakeConnection(fetch_results=[{**rows[0], "tenant_id": OTHER_TENANT}])
    with pytest.raises(TenantIsolationError):
        asyncio.run(
            PostgresRightsRepository(FakeSource(foreign)).get(
                filters={"tenant_id": TENANT, "request_id": REQUEST_ID}
            )
        )


def test_read_refuses_unverified_progress_instead_of_reporting_it_to_the_acl() -> None:
    from app.privacy.service import RightsRepositoryUnavailable

    row = {
        "tenant_id": TENANT,
        "request_id": REQUEST_ID,
        "request_type": "erasure",
        "request_scope": "document",
        "target_document_id": "doc-1",
        "received_at": NOW,
        "due_at": NOW + timedelta(days=30),
        "request_state": "received",
        "store": "postgres.documents",
        "action": "delete",
        "store_state": "done",
        "verified_at": NOW,
        "verification_result_count": 0,
    }

    with pytest.raises(RightsRepositoryUnavailable):
        asyncio.run(
            PostgresRightsRepository(FakeSource(FakeConnection(fetch_results=[row]))).get(
                filters={"tenant_id": TENANT, "request_id": REQUEST_ID}
            )
        )


def test_list_keeps_unscoped_requests_in_tenant_wide_fail_closed_scope() -> None:
    connection = FakeConnection()
    repository = PostgresRightsRepository(FakeSource(connection))

    asyncio.run(repository.list(filters={"tenant_id": TENANT, "document_id": "doc-1"}))

    query, args = connection.calls[0]
    assert "r.target_document_id IS NULL OR r.target_document_id = $2" in query
    assert args == (TENANT, "doc-1")


def test_progress_and_proof_writes_refuse_until_identity_verification_exists() -> None:
    repository = PostgresRightsRepository(FakeSource(FakeConnection()))
    state = opened_request()

    with pytest.raises(Conflict, match="identity verification"):
        asyncio.run(repository.save(tenant_id=TENANT, state=state))

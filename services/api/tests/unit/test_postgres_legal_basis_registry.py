from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from app.errors import Conflict
from app.privacy.legal_basis import Art6Basis, PostgresLegalBasisRegistry, Purpose

TENANT = "00000000-0000-4000-8000-000000000001"
OTHER_TENANT = "00000000-0000-4000-8000-000000000002"
REGISTERED_AT = datetime(2026, 1, 1, tzinfo=UTC)
ROW = {
    "tenant_id": TENANT,
    "document_type": "invoice",
    "basis_ref": "lb-1",
    "basis": "contract",
    "purposes": ["analysis"],
    "registered_at": REGISTERED_AT,
    "consent_proof_ref": None,
    "art14_notice_ref": "notice-1",
    "withdrawn_at": None,
}


class FakeConnection:
    def __init__(self, rows: list[dict[str, Any] | None]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.scoped_tenants: list[str] = []

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        self.calls.append((query, args))
        return self.rows.pop(0)


class FakeSource:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    def __call__(self, tenant_id: str) -> FakeSource:
        self.connection.scoped_tenants.append(tenant_id)
        return self

    async def __aenter__(self) -> FakeConnection:
        return self.connection

    async def __aexit__(self, *args: object) -> None:
        return None


def registry(
    rows: list[dict[str, Any] | None],
) -> tuple[PostgresLegalBasisRegistry, FakeConnection]:
    connection = FakeConnection(rows)
    return PostgresLegalBasisRegistry(FakeSource(connection)), connection


def test_registration_resolves_active_tenant_admin_in_the_insert_statement() -> None:
    repository, connection = registry([ROW])

    created = asyncio.run(
        repository.register_entry(
            tenant_id=TENANT,
            document_type="invoice",
            basis_ref="lb-1",
            basis=Art6Basis.CONTRACT,
            purposes=frozenset({Purpose.ANALYSIS}),
            consent_proof_ref=None,
            art14_notice_ref="notice-1",
            actor_external_subject="subject-1",
        )
    )

    query, args = connection.calls[0]
    assert created.registered_at == REGISTERED_AT
    assert "JOIN memberships AS m" in query
    assert "m.role = 'tenant_admin'" in query
    assert "m.revoked_at IS NULL" in query
    assert args[0] == TENANT
    assert args[6] == "subject-1"
    assert connection.scoped_tenants == [TENANT]


def test_exact_registration_retry_is_idempotent_but_conflicting_retry_fails() -> None:
    repository, _ = registry([None, ROW])

    existing = asyncio.run(
        repository.register_entry(
            tenant_id=TENANT,
            document_type="invoice",
            basis_ref="lb-1",
            basis=Art6Basis.CONTRACT,
            purposes=frozenset({Purpose.ANALYSIS}),
            consent_proof_ref=None,
            art14_notice_ref="notice-1",
            actor_external_subject="subject-1",
        )
    )
    assert existing.registered_at == REGISTERED_AT

    conflicting, _ = registry([None, ROW])
    with pytest.raises(Conflict):
        asyncio.run(
            conflicting.register_entry(
                tenant_id=TENANT,
                document_type="invoice",
                basis_ref="lb-1",
                basis=Art6Basis.LEGAL_OBLIGATION,
                purposes=frozenset({Purpose.ANALYSIS}),
                consent_proof_ref=None,
                art14_notice_ref="notice-1",
                actor_external_subject="subject-1",
            )
        )


def test_withdrawal_is_tenant_scoped_and_only_sets_its_timestamp_once() -> None:
    withdrawn_at = datetime(2026, 1, 2, tzinfo=UTC)
    repository, connection = registry([{**ROW, "withdrawn_at": withdrawn_at}])

    result = asyncio.run(
        repository.withdraw_entry(
            tenant_id=TENANT,
            document_type="invoice",
            basis_ref="lb-1",
            actor_external_subject="subject-1",
        )
    )

    query, args = connection.calls[0]
    assert result.withdrawn_at == withdrawn_at
    assert "l.tenant_id = $1::uuid" in query
    assert "COALESCE(l.withdrawn_at, now())" in query
    assert args == (TENANT, "invoice", "lb-1", "subject-1")
    assert connection.scoped_tenants == [TENANT]


def test_a_row_returned_for_another_tenant_fails_closed() -> None:
    from docagent_shared import TenantIsolationError

    repository, _ = registry([{**ROW, "tenant_id": OTHER_TENANT}])
    with pytest.raises(TenantIsolationError):
        asyncio.run(
            repository.entry_for(
                tenant_id=TENANT,
                document_type="invoice",
                basis_ref="lb-1",
            )
        )

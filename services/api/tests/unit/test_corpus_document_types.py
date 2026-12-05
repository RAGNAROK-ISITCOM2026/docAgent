"""The corpus -> document-type repository: tenant-scoped in the statement, fail-closed on input.

With this mapping empty every upload is refused `corpus_blocked`, which is correct. These tests
pin the configuration path that makes the gate usable without weakening it.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.errors import NotFound, ValidationFailed
from app.privacy.corpus_types import (
    MAX_CORPORA_PER_TENANT,
    CorpusDocumentTypeRepository,
)
from app.privacy.legal_basis import InMemoryLegalBasisRegistry
from app.privacy.service import corpus_legal_basis_present


class FakeConnection:
    """Records every statement and the arguments bound to it."""

    def __init__(
        self,
        rows: dict[tuple[str, str], tuple[str, bool]] | None = None,
        *,
        actor_available: bool = True,
    ) -> None:
        self.rows = rows or {}
        self.actor_available = actor_available
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.scoped_tenants: list[str] = []

    async def fetchval(self, query: str, *args: object) -> object:
        self.calls.append((query, args))
        if "count(*)" in query:
            return sum(
                1 for (tenant, corpus_id) in self.rows if tenant == args[0] and corpus_id != args[1]
            )
        if "INSERT INTO corpus_document_types" in query:
            if not self.actor_available:
                return None
            self.rows[(str(args[0]), str(args[1]))] = (str(args[2]), True)
            return str(args[1])
        if "UPDATE corpus_document_types AS c" in query:
            key = (str(args[0]), str(args[1]))
            if not self.actor_available or key not in self.rows:
                return None
            kind, _ = self.rows[key]
            self.rows[key] = (kind, False)
            return str(args[1])
        entry = self.rows.get((str(args[0]), str(args[1])))
        return entry[0] if entry and entry[1] else None

    async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
        self.calls.append((query, args))
        return [
            {"corpus_id": corpus, "document_type": kind, "active": active}
            for (tenant, corpus), (kind, active) in sorted(self.rows.items())
            if tenant == str(args[0])
        ]

    async def execute(self, query: str, *args: object) -> str:
        self.calls.append((query, args))
        key = (str(args[0]), str(args[1]))
        # The upsert also contains "DO UPDATE", so INSERT has to be matched first.
        if query.lstrip().startswith("UPDATE"):
            if key not in self.rows:
                return "UPDATE 0"
            kind, _ = self.rows[key]
            self.rows[key] = (kind, False)
            return "UPDATE 1"
        self.rows[key] = (str(args[2]), True)
        return "INSERT 0 1"


def repo(connection: FakeConnection) -> CorpusDocumentTypeRepository:
    @asynccontextmanager
    async def source(tenant_id: str):  # type: ignore[no-untyped-def]
        connection.scoped_tenants.append(tenant_id)
        yield connection

    return CorpusDocumentTypeRepository(source)


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def test_a_configured_corpus_resolves_to_its_document_type() -> None:
    connection = FakeConnection({("tenant-a", "corpus-main"): ("invoice", True)})
    assert (
        run(repo(connection).document_type_for(tenant_id="tenant-a", corpus_id="corpus-main"))
        == "invoice"
    )


def test_an_unmapped_corpus_resolves_to_none_so_the_upload_blocks() -> None:
    connection = FakeConnection()
    assert (
        run(repo(connection).document_type_for(tenant_id="tenant-a", corpus_id="corpus-main"))
        is None
    )


def test_an_inactive_corpus_resolves_to_none() -> None:
    """Deactivating a corpus must stop its uploads immediately, not at the next deploy."""
    connection = FakeConnection({("tenant-a", "corpus-retired"): ("invoice", False)})
    assert (
        run(repo(connection).document_type_for(tenant_id="tenant-a", corpus_id="corpus-retired"))
        is None
    )


def test_the_tenant_is_bound_in_the_statement_not_filtered_afterwards() -> None:
    """db/queries/acl.md: the tenant predicate is inside the query. RLS is only the backstop."""
    connection = FakeConnection({("tenant-a", "corpus-main"): ("invoice", True)})
    run(repo(connection).document_type_for(tenant_id="tenant-a", corpus_id="corpus-main"))
    query, args = connection.calls[0]
    assert "tenant_id = $1" in query
    assert args[0] == "tenant-a"
    assert connection.scoped_tenants == ["tenant-a"]


def test_another_tenants_corpus_does_not_resolve() -> None:
    """Inter-tenant: the same corpus id in two tenants is two different configurations."""
    connection = FakeConnection(
        {
            ("tenant-a", "corpus-main"): ("invoice", True),
            ("tenant-b", "corpus-main"): ("contract", True),
        }
    )
    assert (
        run(repo(connection).document_type_for(tenant_id="tenant-b", corpus_id="corpus-main"))
        == "contract"
    )


def test_a_malformed_corpus_id_never_reaches_the_database() -> None:
    connection = FakeConnection()
    for bad in ("corpus main", "../../etc", "a" * 65, ""):
        assert run(repo(connection).document_type_for(tenant_id="tenant-a", corpus_id=bad)) is None
    assert connection.calls == []


def test_configuring_a_corpus_makes_it_resolve() -> None:
    connection = FakeConnection()
    run(
        repo(connection).configure(
            tenant_id="tenant-a",
            corpus_id="corpus-main",
            document_type="invoice",
            actor_external_subject="subject-user-1",
        )
    )
    assert (
        run(repo(connection).document_type_for(tenant_id="tenant-a", corpus_id="corpus-main"))
        == "invoice"
    )


def test_configuration_resolves_the_pseudonym_to_a_tenant_admin_user() -> None:
    connection = FakeConnection()
    run(
        repo(connection).configure(
            tenant_id="tenant-a",
            corpus_id="corpus-main",
            document_type="invoice",
            actor_external_subject="subject-user-1",
        )
    )
    query, args = next(
        call for call in connection.calls if "INSERT INTO corpus_document_types" in call[0]
    )
    assert args == ("tenant-a", "corpus-main", "invoice", "subject-user-1")
    assert "u.tenant_id = $1::uuid" in query
    assert "u.external_subject = $4" in query
    assert "m.role = 'tenant_admin'" in query
    assert "configured_by_user_id, active)" in query
    assert "SELECT $1::uuid, $2, $3, actor.user_id, true" in query


def test_an_unresolvable_actor_cannot_configure_a_corpus() -> None:
    connection = FakeConnection(actor_available=False)
    with pytest.raises(NotFound):
        run(
            repo(connection).configure(
                tenant_id="tenant-a",
                corpus_id="corpus-main",
                document_type="invoice",
                actor_external_subject="unknown-subject",
            )
        )


def test_a_document_type_must_be_a_code_not_free_text() -> None:
    """The shape is what keeps a filename or a sentence out of this column."""
    connection = FakeConnection()
    for bad in ("Invoice 2026.pdf", "jane@example.com", "an invoice", "INVOICE", "x" * 65, ""):
        with pytest.raises(ValidationFailed):
            run(
                repo(connection).configure(
                    tenant_id="tenant-a",
                    corpus_id="corpus-main",
                    document_type=bad,
                    actor_external_subject="subject-user-1",
                )
            )


def test_a_malformed_corpus_id_is_refused_on_write() -> None:
    connection = FakeConnection()
    with pytest.raises(ValidationFailed):
        run(
            repo(connection).configure(
                tenant_id="tenant-a",
                corpus_id="corpus main",
                document_type="invoice",
                actor_external_subject="subject-user-1",
            )
        )


def test_a_tenant_cannot_configure_unbounded_corpora() -> None:
    rows = {("tenant-a", f"corpus-{i}"): ("invoice", True) for i in range(MAX_CORPORA_PER_TENANT)}
    connection = FakeConnection(rows)
    with pytest.raises(ValidationFailed):
        run(
            repo(connection).configure(
                tenant_id="tenant-a",
                corpus_id="corpus-one-too-many",
                document_type="invoice",
                actor_external_subject="subject-user-1",
            )
        )


def test_a_tenant_can_remap_a_corpus_at_its_limit() -> None:
    rows = {
        ("tenant-a", f"corpus-{i}"): ("invoice", True) for i in range(MAX_CORPORA_PER_TENANT - 1)
    }
    rows[("tenant-a", "corpus-main")] = ("invoice", True)
    connection = FakeConnection(rows)
    mapping = run(
        repo(connection).configure(
            tenant_id="tenant-a",
            corpus_id="corpus-main",
            document_type="contract",
            actor_external_subject="subject-user-1",
        )
    )
    assert mapping.document_type == "contract"
    assert len(connection.rows) == MAX_CORPORA_PER_TENANT


def test_deactivating_a_corpus_blocks_it_but_keeps_the_record() -> None:
    connection = FakeConnection({("tenant-a", "corpus-main"): ("invoice", True)})
    run(
        repo(connection).deactivate(
            tenant_id="tenant-a",
            corpus_id="corpus-main",
            actor_external_subject="subject-user-1",
        )
    )
    query, args = next(
        call for call in connection.calls if "UPDATE corpus_document_types AS c" in call[0]
    )
    assert args == ("tenant-a", "corpus-main", "subject-user-1")
    assert "u.tenant_id = $1::uuid" in query
    assert "u.external_subject = $3" in query
    assert "m.role = 'tenant_admin'" in query
    assert (
        run(repo(connection).document_type_for(tenant_id="tenant-a", corpus_id="corpus-main"))
        is None
    )
    # The row survives: it is the record of what the corpus was configured as.
    assert ("tenant-a", "corpus-main") in connection.rows


def test_deactivating_an_unconfigured_corpus_is_not_found() -> None:
    connection = FakeConnection()
    with pytest.raises(NotFound):
        run(
            repo(connection).deactivate(
                tenant_id="tenant-a",
                corpus_id="corpus-main",
                actor_external_subject="subject-user-1",
            )
        )


def test_an_unresolvable_actor_cannot_deactivate_a_corpus() -> None:
    connection = FakeConnection(
        {("tenant-a", "corpus-main"): ("invoice", True)}, actor_available=False
    )
    with pytest.raises(NotFound):
        run(
            repo(connection).deactivate(
                tenant_id="tenant-a",
                corpus_id="corpus-main",
                actor_external_subject="unknown-subject",
            )
        )
    assert connection.rows[("tenant-a", "corpus-main")][1]


def test_listing_is_scoped_to_one_tenant() -> None:
    connection = FakeConnection(
        {
            ("tenant-a", "corpus-main"): ("invoice", True),
            ("tenant-b", "corpus-main"): ("contract", True),
        }
    )
    listed = run(repo(connection).list_for_tenant(tenant_id="tenant-a"))
    assert [m.corpus_id for m in listed] == ["corpus-main"]
    assert listed[0].document_type == "invoice"


def test_the_repository_satisfies_the_port_the_gate_consumes() -> None:
    """End to end: a configured corpus plus a registered basis lets the upload through."""
    from datetime import UTC, datetime

    from app.privacy.legal_basis import Art6Basis, LegalBasisEntry, Purpose

    now = datetime(2026, 1, 1, tzinfo=UTC)
    registry = InMemoryLegalBasisRegistry()
    registry.register(
        LegalBasisEntry(
            tenant_id="tenant-a",
            document_type="invoice",
            basis_ref="lb-1",
            basis=Art6Basis.CONTRACT,
            purposes=frozenset({Purpose.ANALYSIS}),
            registered_at=now,
        )
    )
    connection = FakeConnection({("tenant-a", "corpus-main"): ("invoice", True)})
    corpus_types = repo(connection)

    assert run(
        corpus_legal_basis_present(
            registry,
            corpus_types,
            tenant_id="tenant-a",
            corpus_id="corpus-main",
            basis_ref="lb-1",
            now=now,
        )
    )
    # And an unconfigured corpus still blocks, with the same answer as a missing basis.
    assert not run(
        corpus_legal_basis_present(
            registry,
            corpus_types,
            tenant_id="tenant-a",
            corpus_id="corpus-unknown",
            basis_ref="lb-1",
            now=now,
        )
    )

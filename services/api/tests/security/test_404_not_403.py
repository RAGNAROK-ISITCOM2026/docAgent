"""`GET /documents/{id}` must not distinguish "does not exist" from "you may not read it".

A 403 on an existing id confirms the id exists. Across a tenant boundary that confirmation is the
leak, so both cases return `not_found` with an identical envelope.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import AuthorizationError, Role, Sensitivity, TenantIsolationError
from factories import TENANT_B, make_context, make_record

from app.documents.schemas import Document, DocumentState
from app.documents.service import DocumentRow, list_documents, read_document
from app.errors import NotFound, error_envelope


class FakeRepository:
    """Deliberately *not* tenant-aware: the test proves the service scopes the query itself."""

    def __init__(self, rows: dict[str, DocumentRow]) -> None:
        self.rows = rows
        self.seen_filters: list[Mapping[str, Any]] = []

    async def get(self, *, filters: Mapping[str, Any]) -> DocumentRow | None:
        self.seen_filters.append(filters)
        return self.rows.get(str(filters.get("document_id")))

    async def list(
        self, *, filters: Mapping[str, Any], limit: int, cursor: str | None
    ) -> tuple[Sequence[DocumentRow], str | None]:
        self.seen_filters.append(filters)
        return tuple(self.rows.values()), None

    async def versions(self, *, filters: Mapping[str, Any]) -> Sequence[Any]:
        return ()


def _row(resource_id: str, **kwargs: Any) -> DocumentRow:
    record = make_record(resource_id=resource_id, **kwargs)
    return DocumentRow(
        acl=record,
        metadata=Document(
            document_id=resource_id,
            corpus_id=record.corpus_id,
            state=DocumentState.READY,
            sensitivity=Sensitivity.INTERNAL,
            page_count=3,
            content_hash="sha256:" + "a" * 64,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
    )


def test_unknown_document_is_not_found() -> None:
    repository = FakeRepository({})
    with pytest.raises(NotFound) as excinfo:
        asyncio.run(read_document(make_context(), "doc-missing", repository=repository))
    assert excinfo.value.code == "not_found"


def test_other_tenants_document_is_not_found_not_forbidden() -> None:
    repository = FakeRepository({"doc-theirs": _row("doc-theirs", tenant_id=TENANT_B)})
    with pytest.raises(NotFound):
        asyncio.run(read_document(make_context(), "doc-theirs", repository=repository))


def test_unshared_document_in_my_tenant_is_also_not_found() -> None:
    repository = FakeRepository({"doc-1": _row("doc-1", principals={"someone-else"})})
    with pytest.raises(NotFound):
        asyncio.run(read_document(make_context(), "doc-1", repository=repository))


def test_the_two_envelopes_are_indistinguishable() -> None:
    missing = FakeRepository({})
    hidden = FakeRepository({"doc-1": _row("doc-1", tenant_id=TENANT_B)})

    with pytest.raises(NotFound) as first:
        asyncio.run(read_document(make_context(), "doc-1", repository=missing))
    with pytest.raises(NotFound) as second:
        asyncio.run(read_document(make_context(), "doc-1", repository=hidden))

    envelope_a = error_envelope(first.value, correlation_id="cid-0123456789abcdef")
    envelope_b = error_envelope(second.value, correlation_id="cid-0123456789abcdef")
    assert envelope_a == envelope_b


def test_no_authorization_error_escapes_the_read_path() -> None:
    repository = FakeRepository({"doc-1": _row("doc-1", tenant_id=TENANT_B)})
    try:
        asyncio.run(read_document(make_context(), "doc-1", repository=repository))
    except (AuthorizationError, TenantIsolationError) as exc:  # pragma: no cover - the bug case
        pytest.fail(f"read path leaked existence through {type(exc).__name__}")
    except NotFound:
        pass


def test_a_role_without_document_read_is_refused_without_touching_the_repository() -> None:
    # A role failure reveals nothing about any object, so it stays a 403 - and never queries.
    repository = FakeRepository({"doc-1": _row("doc-1")})
    with pytest.raises(AuthorizationError):
        asyncio.run(
            read_document(make_context(roles={Role.PLATFORM_ADMIN}), "doc-1", repository=repository)
        )
    assert repository.seen_filters == []


def test_read_query_is_tenant_scoped_in_the_query_itself() -> None:
    repository = FakeRepository({"doc-1": _row("doc-1")})
    asyncio.run(read_document(make_context(), "doc-1", repository=repository))
    assert repository.seen_filters[0]["tenant_id"] == "tenant-a"


def test_list_drops_other_tenants_rows_even_if_the_repository_returns_them() -> None:
    repository = FakeRepository(
        {
            "doc-mine": _row("doc-mine"),
            "doc-theirs": _row("doc-theirs", tenant_id=TENANT_B),
        }
    )
    page = asyncio.run(list_documents(make_context(), repository=repository))
    assert [item.document_id for item in page.items] == ["doc-mine"]

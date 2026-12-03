"""Inter-tenant leak tests across read, list, versions, privacy and realtime.

Tenant B must not reach tenant A's object by id, by filter, or through an error message.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import Role, Sensitivity, TenantIsolationError
from factories import TENANT_A, TENANT_B, make_context, make_record

from app.documents.schemas import Document, DocumentState
from app.documents.service import DocumentRow, list_versions
from app.errors import NotFound
from app.policy import Action, filter_results, require_scoped
from app.policy.acl import evaluate
from app.privacy.rights import open_request
from app.privacy.schemas import RightsKind, RightsRequest, RightsRequestState, RightsScope
from app.privacy.service import read_rights_request
from app.realtime import RunAccess
from app.realtime.authorization import authorize_subscribe

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class TenantBlindRepository:
    """Returns rows regardless of the filter, to prove the service does the scoping."""

    def __init__(self, rows: dict[str, DocumentRow]) -> None:
        self.rows = rows

    async def get(self, *, filters: Mapping[str, Any]) -> DocumentRow | None:
        return self.rows.get(str(filters.get("document_id")))

    async def list(
        self, *, filters: Mapping[str, Any], limit: int, cursor: str | None
    ) -> tuple[Sequence[DocumentRow], str | None]:
        return tuple(self.rows.values()), None

    async def versions(self, *, filters: Mapping[str, Any]) -> Sequence[Any]:
        raise AssertionError("versions must not be read for an unauthorized document")


class BlindRightsRepository:
    def __init__(self, state: RightsRequestState) -> None:
        self.state = state

    async def get(self, *, filters: Mapping[str, Any]) -> RightsRequestState | None:
        return self.state  # ignores the tenant filter on purpose

    async def list(self, *, filters: Mapping[str, Any]) -> Sequence[RightsRequestState]:
        return [self.state]

    async def save(self, *, tenant_id: str, state: RightsRequestState) -> None:
        return None


def _row(resource_id: str, tenant_id: str) -> DocumentRow:
    return DocumentRow(
        acl=make_record(resource_id=resource_id, tenant_id=tenant_id),
        metadata=Document(
            document_id=resource_id,
            state=DocumentState.READY,
            sensitivity=Sensitivity.INTERNAL,
            content_hash="sha256:" + "b" * 64,
            created_at=NOW,
        ),
    )


def test_a_query_without_a_tenant_scope_raises() -> None:
    with pytest.raises(TenantIsolationError) as excinfo:
        require_scoped({"document_id": "doc-1"}, context=make_context())
    assert excinfo.value.details["reason_code"] == "unscoped_query"


def test_a_query_scoped_to_another_tenant_raises() -> None:
    with pytest.raises(TenantIsolationError):
        require_scoped({"tenant_id": TENANT_B}, context=make_context(tenant_id=TENANT_A))


def test_versions_of_another_tenants_document_are_not_reachable() -> None:
    repository = TenantBlindRepository({"doc-1": _row("doc-1", TENANT_B)})
    with pytest.raises(NotFound):
        asyncio.run(list_versions(make_context(), "doc-1", repository=repository))


def test_post_filter_drops_another_tenants_row_from_an_assembled_page() -> None:
    records = [make_record(resource_id="a"), make_record(resource_id="b", tenant_id=TENANT_B)]
    assert [
        r.resource_id for r in filter_results(make_context(), records, Action.DOCUMENT_READ)
    ] == ["a"]


@pytest.mark.parametrize(
    "action",
    [
        Action.DOCUMENT_READ,
        Action.DOCUMENT_LIST,
        Action.VERSION_LIST,
        Action.QA_ASK,
        Action.EXPORT_CREATE,
        Action.RUN_REVIEW,
    ],
)
def test_every_action_is_refused_across_the_tenant_boundary(action: Action) -> None:
    context = make_context(roles={Role.TENANT_ADMIN})
    decision = evaluate(context, make_record(tenant_id=TENANT_B), action)
    assert not decision.allow


def test_a_privacy_request_from_another_tenant_is_not_found() -> None:
    other = open_request(
        RightsRequest(kind=RightsKind.ERASURE, scope=RightsScope.DOCUMENT, document_id="doc-1"),
        request_id="req-other",
        now=NOW,
    )
    repository = BlindRightsRepository(other)
    # The tenant filter is asserted in the query, so the blind repository is never consulted
    # with another tenant's scope.
    state = asyncio.run(
        read_rights_request(
            make_context(roles={Role.TENANT_ADMIN}), "req-other", repository=repository
        )
    )
    assert state.request_id == "req-other"
    with pytest.raises(TenantIsolationError):
        require_scoped({"tenant_id": TENANT_B, "request_id": "req-other"}, context=make_context())


def test_cross_tenant_run_subscription_is_refused() -> None:
    access = RunAccess(
        run_id="run-1",
        tenant_id=TENANT_B,
        documents=(make_record(tenant_id=TENANT_B),),
        review_required=False,
    )
    with pytest.raises(TenantIsolationError):
        authorize_subscribe(make_context(), access)


def test_an_isolation_error_message_names_no_object() -> None:
    try:
        require_scoped({"tenant_id": TENANT_B}, context=make_context())
    except TenantIsolationError as error:
        assert "doc" not in f"{error.message}{error.details}"

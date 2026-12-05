"""An art. 18 restriction and an art. 17 erasure actually reach the ACL.

`policy/acl.py` has honoured `access_blocked` and `frozen` from the start, but nothing anywhere
set either flag, so both denial branches were unreachable and an open restriction blocked nothing.
These tests drive the whole path: open a rights request -> derive its effects -> stamp them on the
record -> watch the ACL refuse.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from docagent_shared import AuthorizationError, Role
from factories import make_context, make_record

from app.composition import InMemoryRightsRepository, _apply_privacy_flags
from app.errors import InternalError
from app.policy.acl import evaluate, with_privacy_flags
from app.policy.decisions import Reason
from app.policy.permissions import FROZEN_DOCUMENT_FORBIDDEN, Action
from app.policy.service import authorize_object, filter_results
from app.privacy.rights import NO_RESTRICTION, open_request, restriction_effects
from app.privacy.schemas import RightsKind, RightsRequest, RightsScope
from app.privacy.service import RightsRepositoryUnavailable

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def effects_for(kind: RightsKind):  # type: ignore[no-untyped-def]
    state = open_request(
        RightsRequest(kind=kind, scope=RightsScope.DOCUMENT, document_id="doc-1"),
        request_id="req-1",
        now=NOW,
    )
    return restriction_effects((state,))


def restricted_record():  # type: ignore[no-untyped-def]
    effects = effects_for(RightsKind.RESTRICTION)
    return with_privacy_flags(
        make_record(), access_blocked=effects.access_blocked, frozen=effects.frozen
    )


def test_an_open_restriction_denies_a_read_of_the_document() -> None:
    """The art. 18 denial at acl.py step 3a is reachable from a real request."""
    context = make_context(roles={Role.READER})
    decision = evaluate(context, restricted_record(), Action.DOCUMENT_READ)
    assert not decision.allow
    assert decision.reason is Reason.ACCESS_BLOCKED


def test_an_open_restriction_raises_through_the_service_gate() -> None:
    context = make_context(roles={Role.READER})
    with pytest.raises(AuthorizationError) as excinfo:
        authorize_object(context, restricted_record(), Action.DOCUMENT_READ, audited=False)
    assert excinfo.value.details["reason_code"] == Reason.ACCESS_BLOCKED.value


@pytest.mark.parametrize("action", sorted(FROZEN_DOCUMENT_FORBIDDEN, key=lambda a: a.value))
def test_a_frozen_document_refuses_llm_rag_and_export(action: Action) -> None:
    """Art. 18/21: frozen means no LLM, no RAG, no export - whatever the caller's role."""
    effects = effects_for(RightsKind.OBJECTION)
    # Isolate the freeze from the block so step 3b is the branch under test.
    record = with_privacy_flags(make_record(), access_blocked=False, frozen=effects.frozen)
    context = make_context(roles={Role.TENANT_ADMIN})
    decision = evaluate(context, record, action)
    assert not decision.allow
    assert decision.reason is Reason.DOCUMENT_FROZEN


def test_an_open_erasure_blocks_access_before_the_grant_is_consulted() -> None:
    """A privacy gate outranks any ACL entry: the user is an explicit principal and still denied."""
    effects = effects_for(RightsKind.ERASURE)
    record = with_privacy_flags(
        make_record(principals={"user-1"}), access_blocked=effects.access_blocked, frozen=False
    )
    decision = evaluate(make_context(roles={Role.READER}), record, Action.DOCUMENT_READ)
    assert not decision.allow and decision.reason is Reason.ACCESS_BLOCKED


def test_a_tenant_admin_cannot_read_a_restricted_document_either() -> None:
    """No role overrides a restriction; the fix is never a wider ACL."""
    context = make_context(roles={Role.TENANT_ADMIN})
    decision = evaluate(context, restricted_record(), Action.DOCUMENT_READ)
    assert not decision.allow and decision.reason is Reason.ACCESS_BLOCKED


def test_no_open_request_leaves_the_record_readable() -> None:
    """The overlay must not deny by default, or every document would be unreadable."""
    record = with_privacy_flags(
        make_record(principals={"user-1"}),
        access_blocked=NO_RESTRICTION.access_blocked,
        frozen=NO_RESTRICTION.frozen,
    )
    decision = evaluate(make_context(roles={Role.READER}), record, Action.DOCUMENT_READ)
    assert decision.allow


def test_an_access_request_does_not_restrict_the_document() -> None:
    """Art. 15 is read-only: it must not lock the subject out of their own data."""
    effects = effects_for(RightsKind.ACCESS)
    record = with_privacy_flags(
        make_record(principals={"user-1"}),
        access_blocked=effects.access_blocked,
        frozen=effects.frozen,
    )
    assert evaluate(make_context(roles={Role.READER}), record, Action.DOCUMENT_READ).allow


def test_the_overlay_never_lifts_an_existing_restriction() -> None:
    """Monotonic: two independent sources of a denial must not cancel each other out."""
    already = make_record(access_blocked=True, frozen=True)
    relaxed = with_privacy_flags(already, access_blocked=False, frozen=False)
    assert relaxed.access_blocked and relaxed.frozen
    decision = evaluate(make_context(roles={Role.READER}), relaxed, Action.DOCUMENT_READ)
    assert not decision.allow and decision.reason is Reason.ACCESS_BLOCKED


def test_the_overlay_adds_nothing_else_to_the_record() -> None:
    """It sets two flags and touches nothing: an overlay that could change a grant is a hole."""
    base = make_record(principals={"user-1"}, roles_allowed={Role.READER})
    overlaid = with_privacy_flags(base, access_blocked=True, frozen=True)
    unchanged = overlaid.model_dump(exclude={"access_blocked", "frozen"})
    assert unchanged == base.model_dump(exclude={"access_blocked", "frozen"})


@pytest.mark.parametrize(
    ("kind", "action", "reason"),
    [
        (RightsKind.RESTRICTION, Action.DOCUMENT_READ, Reason.ACCESS_BLOCKED),
        (RightsKind.ERASURE, Action.DOCUMENT_READ, Reason.ACCESS_BLOCKED),
    ],
)
def test_composition_applies_open_privacy_flags_before_acl_evaluation(
    kind: RightsKind, action: Action, reason: Reason
) -> None:
    """The live document ACL assembly must apply both open-rights denial types."""
    context = make_context(roles={Role.READER})
    repository = InMemoryRightsRepository()
    state = open_request(
        RightsRequest(kind=kind, scope=RightsScope.DOCUMENT, document_id="doc-1"),
        request_id="req-live-assembly",
        now=NOW,
    )
    asyncio.run(
        repository.save_request(tenant_id=str(context.tenant_id), state=state, document_id="doc-1")
    )

    record = asyncio.run(_apply_privacy_flags(make_record(), rights_repository=repository))
    decision = evaluate(context, record, action)
    assert not decision.allow and decision.reason is reason
    assert filter_results(context, [record], action) == ()


def test_composition_does_not_apply_another_documents_restriction() -> None:
    context = make_context(roles={Role.READER})
    repository = InMemoryRightsRepository()
    state = open_request(
        RightsRequest(kind=RightsKind.RESTRICTION, scope=RightsScope.DOCUMENT, document_id="doc-2"),
        request_id="req-other-document",
        now=NOW,
    )
    asyncio.run(
        repository.save_request(tenant_id=str(context.tenant_id), state=state, document_id="doc-2")
    )

    record = asyncio.run(
        _apply_privacy_flags(make_record(resource_id="doc-1"), rights_repository=repository)
    )
    assert not record.access_blocked and not record.frozen
    assert evaluate(context, record, Action.DOCUMENT_READ).allow


def test_composition_refuses_acl_assembly_when_the_rights_register_is_unavailable() -> None:
    class Unavailable:
        async def list(self, *, filters: object) -> None:
            raise RightsRepositoryUnavailable("unavailable")

    with pytest.raises(InternalError) as excinfo:
        asyncio.run(_apply_privacy_flags(make_record(), rights_repository=Unavailable()))
    assert excinfo.value.details["reason_code"] == "restriction_unavailable"

"""Break-glass: the only path by which a `platform_admin` reads tenant content.

`permissions.py` gives `platform_admin` no content action at all, so every grant here is an
exception carved out of a deliberate zero. These tests check two things: that a grant cannot be
issued wider than policy allows, and that `covers` refuses every near-miss — wrong tenant, wrong
subject, wrong document, wrong action, expired, revoked.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from docagent_shared import RequestContext, Role
from factories import TENANT_A, TENANT_B, make_context

from app.errors import ValidationFailed
from app.policy.breakglass import MAX_TTL, BreakglassGrant, covers, issue
from app.policy.permissions import CONTENT_ACTIONS, ROLE_ACTIONS, Action

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
DOCS = frozenset({"doc-1", "doc-2"})
ACTIONS = frozenset({Action.DOCUMENT_READ})


def _grant(
    *,
    tenant_id: str = TENANT_A,
    subject_user_id: str = "ops-1",
    document_ids: frozenset[str] = DOCS,
    actions: frozenset[Action] = ACTIONS,
    ttl: timedelta = timedelta(minutes=30),
) -> BreakglassGrant:
    return issue(
        grant_id="bg-1",
        tenant_id=tenant_id,
        subject_user_id=subject_user_id,
        document_ids=document_ids,
        actions=actions,
        granted_by="tenant-admin-1",
        now=NOW,
        ttl=ttl,
    )


def _operator(*, tenant_id: str = TENANT_A, user_id: str = "ops-1") -> RequestContext:
    return make_context(tenant_id=tenant_id, user_id=user_id, roles={Role.PLATFORM_ADMIN})


# --------------------------------------------------------------------- issuing


def test_the_role_matrix_gives_platform_admin_nothing_to_escalate_from() -> None:
    # If this ever fails, break-glass has stopped being the only path and these tests are moot.
    assert not ROLE_ACTIONS[Role.PLATFORM_ADMIN] & CONTENT_ACTIONS


def test_a_grant_expires_at_now_plus_ttl_and_starts_unrevoked() -> None:
    grant = _grant(ttl=timedelta(minutes=30))
    assert grant.expires_at == NOW + timedelta(minutes=30)
    assert grant.revoked is False


def test_a_ttl_over_the_cap_is_refused() -> None:
    with pytest.raises(ValidationFailed) as caught:
        _grant(ttl=MAX_TTL + timedelta(seconds=1))
    # The refusal names the setting, so an operator knows which knob to argue with.
    assert "POLICY_BREAKGLASS_MAX_TTL" in str(caught.value.details)


def test_a_ttl_exactly_at_the_cap_is_allowed() -> None:
    assert _grant(ttl=MAX_TTL).expires_at == NOW + MAX_TTL


def test_the_cap_is_one_hour() -> None:
    assert MAX_TTL == timedelta(hours=1)


@pytest.mark.parametrize("ttl", [timedelta(0), timedelta(seconds=-1)])
def test_a_zero_or_negative_ttl_is_refused(ttl: timedelta) -> None:
    with pytest.raises(ValidationFailed):
        _grant(ttl=ttl)


def test_a_grant_naming_no_document_is_refused() -> None:
    # A grant with no named document would be a tenant-wide key with an expiry date.
    with pytest.raises(ValidationFailed) as caught:
        _grant(document_ids=frozenset())
    assert "document_ids" in str(caught.value.details)


# --------------------------------------------------------------------- covering


def test_a_valid_grant_covers_the_named_document_and_action() -> None:
    assert covers(_grant(), _operator(), document_id="doc-1", action=Action.DOCUMENT_READ, now=NOW)


def test_a_document_outside_the_grant_is_not_covered() -> None:
    assert not covers(
        _grant(), _operator(), document_id="doc-99", action=Action.DOCUMENT_READ, now=NOW
    )


def test_an_action_outside_the_grant_is_not_covered() -> None:
    assert not covers(
        _grant(), _operator(), document_id="doc-1", action=Action.EXPORT_CREATE, now=NOW
    )


def test_a_caller_without_platform_admin_is_not_covered() -> None:
    # Break-glass is not a way for an ordinary role to widen itself.
    tenant_admin = make_context(user_id="ops-1", roles={Role.TENANT_ADMIN})
    assert not covers(
        _grant(), tenant_admin, document_id="doc-1", action=Action.DOCUMENT_READ, now=NOW
    )


def test_a_grant_for_another_tenant_is_not_covered() -> None:
    assert not covers(
        _grant(tenant_id=TENANT_B),
        _operator(tenant_id=TENANT_A),
        document_id="doc-1",
        action=Action.DOCUMENT_READ,
        now=NOW,
    )


def test_a_grant_issued_to_someone_else_is_not_covered() -> None:
    # The grant is bound to one operator; a colleague cannot ride it.
    assert not covers(
        _grant(subject_user_id="ops-1"),
        _operator(user_id="ops-2"),
        document_id="doc-1",
        action=Action.DOCUMENT_READ,
        now=NOW,
    )


# --------------------------------------------------------------------- expiry


def test_expiry_is_enforced_server_side() -> None:
    grant = _grant(ttl=timedelta(minutes=30))
    later = NOW + timedelta(minutes=31)
    assert not grant.active_at(later)
    assert not covers(
        grant, _operator(), document_id="doc-1", action=Action.DOCUMENT_READ, now=later
    )


def test_the_expiry_instant_itself_is_already_closed() -> None:
    # `active_at` is `now < expires_at`, so the boundary is closed, not open.
    grant = _grant(ttl=timedelta(minutes=30))
    assert not grant.active_at(grant.expires_at)


def test_a_revoked_grant_stops_covering_immediately() -> None:
    revoked = replace(_grant(), revoked=True)
    assert not revoked.active_at(NOW)
    assert not covers(
        revoked, _operator(), document_id="doc-1", action=Action.DOCUMENT_READ, now=NOW
    )

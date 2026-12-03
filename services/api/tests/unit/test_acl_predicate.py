"""The canonical tenant + ACL predicate, branch by branch. Every branch must fail closed."""

from __future__ import annotations

import pytest
from docagent_shared import AuthorizationError, Role, TenantIsolationError
from factories import TENANT_B, make_context, make_record

from app.policy import Action, authorize_object, filter_results
from app.policy.acl import ResourceState, evaluate, may
from app.policy.decisions import Reason


def test_grant_by_principal_allows() -> None:
    context = make_context(roles={Role.READER})
    assert may(context, make_record(principals={"user-1"}), Action.DOCUMENT_READ)


def test_grant_by_role_allows() -> None:
    context = make_context(roles={Role.READER})
    record = make_record(principals=set(), roles_allowed={Role.READER})
    assert may(context, record, Action.DOCUMENT_READ)


def test_absent_grant_denies() -> None:
    context = make_context(roles={Role.READER})
    decision = evaluate(context, make_record(principals={"someone-else"}), Action.DOCUMENT_READ)
    assert (decision.allow, decision.reason) == (False, Reason.ACL_DENIED)


def test_cross_tenant_record_denies_with_isolation_reason() -> None:
    decision = evaluate(
        make_context(roles={Role.READER}),
        make_record(tenant_id=TENANT_B),
        Action.DOCUMENT_READ,
    )
    assert (decision.allow, decision.reason) == (False, Reason.TENANT_MISMATCH)


def test_cross_tenant_raises_tenant_isolation_error() -> None:
    with pytest.raises(TenantIsolationError):
        authorize_object(
            make_context(roles={Role.READER}), make_record(tenant_id=TENANT_B), Action.DOCUMENT_READ
        )


def test_role_is_checked_before_the_grant() -> None:
    # An explicit ACL entry must not substitute for the role.
    context = make_context(roles={Role.READER})
    decision = evaluate(context, make_record(), Action.DOCUMENT_DELETE)
    assert decision.reason is Reason.ROLE_DENIED


def test_stale_acl_version_denies() -> None:
    context = make_context(roles={Role.READER}, acl_version="6")
    decision = evaluate(context, make_record(acl_version="7"), Action.DOCUMENT_READ)
    assert decision.reason is Reason.ACL_VERSION_STALE


def test_other_corpus_denies() -> None:
    context = make_context(roles={Role.READER}, corpus_id="corpus-other")
    assert evaluate(context, make_record(), Action.DOCUMENT_READ).reason is Reason.CORPUS_DENIED


def test_erased_document_denies_before_any_grant() -> None:
    record = make_record(state=ResourceState.ERASED, principals={"user-1"})
    assert evaluate(make_context(), record, Action.DOCUMENT_READ).reason is Reason.DOCUMENT_ERASED


def test_blocked_access_outranks_the_acl() -> None:
    record = make_record(access_blocked=True)
    assert evaluate(make_context(), record, Action.DOCUMENT_READ).reason is Reason.ACCESS_BLOCKED


def test_quarantined_document_is_not_readable() -> None:
    record = make_record(state=ResourceState.QUARANTINED)
    assert evaluate(make_context(), record, Action.DOCUMENT_READ).reason is Reason.QUARANTINED


def test_frozen_document_refuses_export_but_allows_metadata_read() -> None:
    context = make_context(roles={Role.EDITOR})
    record = make_record(frozen=True)
    assert evaluate(context, record, Action.EXPORT_CREATE).reason is Reason.DOCUMENT_FROZEN
    assert may(context, record, Action.DOCUMENT_READ)


def test_postfilter_drops_what_the_first_check_would_have_refused() -> None:
    context = make_context(roles={Role.READER})
    records = [
        make_record(resource_id="doc-mine"),
        make_record(resource_id="doc-theirs", tenant_id=TENANT_B),
        make_record(resource_id="doc-unshared", principals={"other"}),
    ]
    kept = filter_results(context, records, Action.DOCUMENT_READ)
    assert [record.resource_id for record in kept] == ["doc-mine"]


def test_authorize_object_raises_authorization_error_on_acl_denial() -> None:
    with pytest.raises(AuthorizationError):
        authorize_object(make_context(), make_record(principals={"other"}), Action.DOCUMENT_READ)


def test_decision_is_never_maybe() -> None:
    decision = evaluate(make_context(), make_record(), Action.DOCUMENT_READ)
    assert isinstance(decision.allow, bool)

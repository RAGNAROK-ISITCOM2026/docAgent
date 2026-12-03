"""Role enforcement: the matrix, `require_roles`, and the privileges nobody gets by default."""

from __future__ import annotations

import pytest
from docagent_shared import AuthorizationError, Role
from factories import make_context

from app.policy import Action, require_permission, require_roles
from app.policy.permissions import (
    CONTENT_ACTIONS,
    ROLE_ACTIONS,
    actions_for,
    roles_granting,
)


def test_every_role_has_an_explicit_entry() -> None:
    assert set(ROLE_ACTIONS) == set(Role)


def test_platform_admin_has_no_content_action() -> None:
    # The whole point of the role split: operating the platform is not reading its tenants.
    assert not ROLE_ACTIONS[Role.PLATFORM_ADMIN] & CONTENT_ACTIONS


@pytest.mark.parametrize(
    ("role", "action", "expected"),
    [
        (Role.READER, Action.DOCUMENT_READ, True),
        (Role.READER, Action.DOCUMENT_UPLOAD, False),
        (Role.READER, Action.RUN_REVIEW, False),
        (Role.EDITOR, Action.DOCUMENT_UPLOAD, True),
        (Role.EDITOR, Action.RUN_REVIEW, False),
        (Role.EDITOR, Action.DOCUMENT_DELETE, False),
        (Role.REVIEWER, Action.RUN_REVIEW, True),
        (Role.REVIEWER, Action.DOCUMENT_UPLOAD, False),
        (Role.TENANT_ADMIN, Action.DOCUMENT_DELETE, True),
        (Role.TENANT_ADMIN, Action.PROVIDER_ADMIN, True),
        (Role.AUDITOR, Action.AUDIT_READ, True),
        (Role.AUDITOR, Action.DOCUMENT_READ, False),
        (Role.PLATFORM_ADMIN, Action.DOCUMENT_READ, False),
        (Role.PLATFORM_ADMIN, Action.PLATFORM_OPERATE, True),
    ],
)
def test_matrix_pairs(role: Role, action: Action, expected: bool) -> None:
    assert (action in ROLE_ACTIONS[role]) is expected


def test_audit_read_is_limited_to_auditor() -> None:
    assert roles_granting(Action.AUDIT_READ) == frozenset({Role.AUDITOR})


def test_require_roles_allows_any_of() -> None:
    context = make_context(roles={Role.REVIEWER})
    require_roles(context, Role.REVIEWER, Role.TENANT_ADMIN)


def test_require_roles_refuses_a_missing_role() -> None:
    context = make_context(roles={Role.READER})
    with pytest.raises(AuthorizationError) as excinfo:
        require_roles(context, Role.REVIEWER)
    assert excinfo.value.code == "authorization_denied"


def test_require_roles_without_a_requirement_refuses() -> None:
    # An empty requirement must not read as "no restriction".
    with pytest.raises(AuthorizationError):
        require_roles(make_context())


def test_require_permission_refuses_an_unmatched_action() -> None:
    context = make_context(roles={Role.READER})
    with pytest.raises(AuthorizationError):
        require_permission(context, Action.DOCUMENT_UPLOAD)


def test_require_permission_allows_a_granted_action() -> None:
    require_permission(make_context(roles={Role.EDITOR}), Action.DOCUMENT_UPLOAD)


def test_role_denial_message_carries_no_user_identifier() -> None:
    # user_id can be an email in some deployments, so it must not reach the error details.
    context = make_context(roles={Role.READER}, user_id="user-xyz")
    with pytest.raises(AuthorizationError) as excinfo:
        require_roles(context, Role.TENANT_ADMIN)
    assert "user_id" not in excinfo.value.details


def test_actions_for_unions_roles() -> None:
    both = actions_for(frozenset({Role.READER, Role.REVIEWER}))
    assert Action.RUN_REVIEW in both and Action.DOCUMENT_READ in both

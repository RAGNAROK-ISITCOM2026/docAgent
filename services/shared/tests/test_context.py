from __future__ import annotations

import pytest
from pydantic import ValidationError

from docagent_shared import (
    CONTENT_ROLES,
    AuthorizationError,
    CorrelationId,
    RequestContext,
    Role,
    RunId,
    TenantId,
)


def _ctx(roles: frozenset[Role], **overrides: object) -> RequestContext:
    fields: dict[str, object] = {
        "tenant_id": TenantId("tenant-a"),
        "user_id": "user-1",
        "roles": roles,
        "acl_version": "acl-7",
        "corpus_id": "corpus-legal",
        "run_id": RunId("run-1"),
        "correlation_id": CorrelationId("corr-1"),
    }
    fields.update(overrides)
    return RequestContext(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "field", ["tenant_id", "user_id", "acl_version", "corpus_id", "run_id", "correlation_id"]
)
@pytest.mark.parametrize("blank", ["", "   "])
def test_identifier_fields_reject_blank(field: str, blank: str) -> None:
    with pytest.raises(ValidationError):
        _ctx(frozenset({Role.READER}), **{field: blank})


def test_frozen(ctx: RequestContext) -> None:
    with pytest.raises(ValidationError):
        ctx.tenant_id = TenantId("tenant-b")


def test_requires_passes_when_any_role_matches() -> None:
    context = _ctx(frozenset({Role.EDITOR}))
    context.requires(Role.EDITOR, Role.TENANT_ADMIN)


def test_requires_raises_when_no_role_matches() -> None:
    with pytest.raises(AuthorizationError) as raised:
        _ctx(frozenset({Role.READER})).requires(Role.EDITOR)
    assert raised.value.code == "authorization_denied"
    assert raised.value.details["required_any_of"] == ["editor"]


def test_requires_with_no_argument_fails_closed() -> None:
    with pytest.raises(AuthorizationError):
        _ctx(frozenset({Role.TENANT_ADMIN})).requires()


def test_empty_role_set_is_denied_everything() -> None:
    context = _ctx(frozenset())
    with pytest.raises(AuthorizationError):
        context.requires(Role.READER)
    with pytest.raises(AuthorizationError):
        context.requires_content_access()


@pytest.mark.parametrize("role", sorted(CONTENT_ROLES))
def test_platform_admin_never_satisfies_a_content_role(role: Role) -> None:
    context = _ctx(frozenset({Role.PLATFORM_ADMIN}))
    with pytest.raises(AuthorizationError):
        context.requires(role)


def test_platform_admin_has_no_tenant_content_access() -> None:
    assert Role.PLATFORM_ADMIN not in CONTENT_ROLES
    with pytest.raises(AuthorizationError):
        _ctx(frozenset({Role.PLATFORM_ADMIN})).requires_content_access()


def test_content_access_granted_to_a_tenant_role() -> None:
    _ctx(frozenset({Role.REVIEWER})).requires_content_access()


def test_cache_scope_carries_tenant_user_acl_and_corpus(ctx: RequestContext) -> None:
    assert ctx.cache_scope() == "tenant-a:user-1:acl-7:corpus-legal"


def test_log_fields_are_identifiers_only_and_exclude_user_id(ctx: RequestContext) -> None:
    fields = ctx.log_fields()
    assert "user_id" not in fields
    assert fields["tenant_id"] == "tenant-a"
    assert fields["role_count"] == 1


def test_authorization_error_details_never_include_user_id() -> None:
    with pytest.raises(AuthorizationError) as raised:
        _ctx(frozenset({Role.READER}), user_id="person@example.com").requires(Role.EDITOR)
    rendered = repr(raised.value.details) + str(raised.value)
    assert "example.com" not in rendered


def test_context_is_hashable_so_it_can_key_a_cache(ctx: RequestContext) -> None:
    assert hash(ctx) == hash(ctx.model_copy())


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        _ctx(frozenset({Role.READER}), job_id="job-1")

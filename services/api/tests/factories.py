"""Object factories for the suite. No fastapi, no database, no network: these tests exercise the rules, and the
rules deliberately live in plain Python so they can be exercised exactly like this.
"""

from __future__ import annotations

from docagent_shared import CorrelationId, RequestContext, Role, RunId, Sensitivity, TenantId

from app.policy.acl import AclRecord, ResourceState

TENANT_A = "tenant-a"
TENANT_B = "tenant-b"
ACL_VERSION = "7"
CORPUS = "corpus-main"


def make_context(
    *,
    tenant_id: str = TENANT_A,
    user_id: str = "user-1",
    roles: frozenset[Role] | set[Role] | None = None,
    acl_version: str = ACL_VERSION,
    corpus_id: str = CORPUS,
) -> RequestContext:
    return RequestContext(
        tenant_id=TenantId(tenant_id),
        user_id=user_id,
        roles=frozenset(roles or {Role.READER}),
        acl_version=acl_version,
        corpus_id=corpus_id,
        run_id=RunId("run-1"),
        correlation_id=CorrelationId("cid-0123456789abcdef"),
    )


def make_record(
    *,
    resource_id: str = "doc-1",
    tenant_id: str = TENANT_A,
    corpus_id: str = CORPUS,
    acl_version: str = ACL_VERSION,
    state: ResourceState = ResourceState.READY,
    principals: frozenset[str] | set[str] | None = None,
    roles_allowed: frozenset[Role] | set[Role] | None = None,
    frozen: bool = False,
    access_blocked: bool = False,
    sensitivity: Sensitivity = Sensitivity.INTERNAL,
) -> AclRecord:
    return AclRecord(
        resource_id=resource_id,
        tenant_id=tenant_id,
        corpus_id=corpus_id,
        acl_version=acl_version,
        state=state,
        sensitivity=sensitivity,
        principals=frozenset(principals or {"user-1"}),
        roles_allowed=frozenset(roles_allowed or set()),
        frozen=frozen,
        access_blocked=access_blocked,
    )

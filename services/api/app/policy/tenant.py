"""Tenant scoping is structural: a repository call without a tenant scope raises here rather than
returning rows. The scope object is what repositories accept — not a bare id a caller might forget
to pass, and not a filter applied after the rows have already been fetched.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from docagent_shared import RequestContext, TenantIsolationError


@dataclass(frozen=True, slots=True)
class TenantScope:
    tenant_id: str
    acl_version: str

    def as_filter(self) -> dict[str, str]:
        """Goes into the WHERE clause of the query itself, never into a post-hoc filter."""
        return {"tenant_id": self.tenant_id}


def scope_of(context: RequestContext) -> TenantScope:
    return TenantScope(tenant_id=str(context.tenant_id), acl_version=context.acl_version)


def require_scoped(filters: Mapping[str, Any], *, context: RequestContext) -> dict[str, Any]:
    """Assert the query carries this caller's tenant before it is executed."""
    tenant_id = filters.get("tenant_id")
    if not tenant_id:
        raise TenantIsolationError(
            "query built without a tenant scope",
            tenant_id=str(context.tenant_id),
            reason_code="unscoped_query",
        )
    if str(tenant_id) != str(context.tenant_id):
        raise TenantIsolationError(
            "query scope does not match the caller's tenant",
            tenant_id=str(context.tenant_id),
            reason_code="tenant_mismatch",
        )
    return dict(filters)


def belongs_to(context: RequestContext, tenant_id: str | None) -> bool:
    return bool(tenant_id) and str(tenant_id) == str(context.tenant_id)


__all__ = ["TenantScope", "belongs_to", "require_scoped", "scope_of"]

"""`policy`'s public interface. Every other module imports from here, never from the internals.

No module decides access for itself: `documents`, `privacy`, `realtime`, `llm` and `jobs` call in
and obey the answer.
"""

from __future__ import annotations

from collections.abc import Iterable

from docagent_shared import AuthorizationError, RequestContext, Role

from . import audit
from .acl import AclRecord, authorize, evaluate, may, postfilter, with_privacy_flags
from .acl_versions import (
    ACL_DEPENDENT_NAMESPACES,
    AclCacheInvalidator,
    AclVersionRegistry,
    AclVersionStore,
)
from .backpressure import BackPressureVerdict, admit
from .decisions import Decision, Reason, deny
from .permissions import CONTENT_ACTIONS, Action, actions_for
from .quotas import (
    QuotaKind,
    QuotaPolicy,
    QuotaVerdict,
    consume_quota,
    enforce_run_duration,
    enforce_upload_caps,
)
from .tenant import TenantScope, require_scoped, scope_of
from .usage import (
    InMemoryUsageCounter,
    UsageCounterPort,
    UsageUnavailable,
    consume_usage_quota,
    read_usage,
)


def require_roles(context: RequestContext, *roles: Role) -> None:
    """Any-of role gate, audited. Raises `AuthorizationError`; never returns a partial result."""
    try:
        context.requires(*roles)
    except AuthorizationError:
        audit.record_dropped(context, action="role_check", dropped_count=1)
        raise


def require_permission(context: RequestContext, action: Action) -> None:
    """Role -> action gate for routes with no object yet (list, create, admin)."""
    if action not in actions_for(context.roles):
        decision = deny(context, action, Reason.ROLE_DENIED)
        audit.record(decision, context)
        decision.raise_if_denied()


def authorize_object(
    context: RequestContext, record: AclRecord, action: Action, *, audited: bool = True
) -> Decision:
    """The before-the-work check. Raises on denial so no caller can forget the return value."""
    decision = evaluate(context, record, action)
    if audited:
        audit.record(decision, context, resource_id=record.resource_id)
    decision.raise_if_denied()
    return decision


def filter_results(
    context: RequestContext, records: Iterable[AclRecord], action: Action
) -> tuple[AclRecord, ...]:
    """The after-the-work check, applied to every list, page and evidence pack."""
    kept, dropped = postfilter(context, records, action)
    audit.record_dropped(context, action=action.value, dropped_count=len(dropped))
    return kept


def is_content_action(action: Action) -> bool:
    return action in CONTENT_ACTIONS


__all__ = [
    "ACL_DEPENDENT_NAMESPACES",
    "AclCacheInvalidator",
    "AclRecord",
    "AclVersionRegistry",
    "AclVersionStore",
    "Action",
    "BackPressureVerdict",
    "Decision",
    "InMemoryUsageCounter",
    "QuotaKind",
    "QuotaPolicy",
    "QuotaVerdict",
    "Role",
    "TenantScope",
    "UsageCounterPort",
    "UsageUnavailable",
    "admit",
    "authorize",
    "authorize_object",
    "consume_quota",
    "consume_usage_quota",
    "enforce_run_duration",
    "enforce_upload_caps",
    "filter_results",
    "is_content_action",
    "may",
    "read_usage",
    "require_permission",
    "require_roles",
    "require_scoped",
    "scope_of",
    "with_privacy_flags",
]

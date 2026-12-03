"""The allow/deny result. Never "maybe", and always with a reason code fit for the audit journal."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from docagent_shared import AuthorizationError, RequestContext, TenantIsolationError

from .permissions import Action


class Reason(StrEnum):
    ALLOWED = "allowed"
    TENANT_MISMATCH = "tenant_mismatch"
    ROLE_DENIED = "role_denied"
    ACL_DENIED = "acl_denied"
    ACL_VERSION_STALE = "acl_version_stale"
    CORPUS_DENIED = "corpus_denied"
    DOCUMENT_ERASED = "document_erased"
    DOCUMENT_FROZEN = "document_frozen"
    ACCESS_BLOCKED = "access_blocked"
    QUARANTINED = "quarantined"


@dataclass(frozen=True, slots=True)
class Decision:
    allow: bool
    reason: Reason
    action: Action
    tenant_id: str
    acl_version: str

    def raise_if_denied(self) -> None:
        """Isolation failures are a distinct error type: they are an incident, not a 403."""
        if self.allow:
            return
        if self.reason is Reason.TENANT_MISMATCH:
            raise TenantIsolationError(
                "object is outside the caller's tenant",
                tenant_id=self.tenant_id,
                reason_code=self.reason.value,
                action=self.action.value,
            )
        raise AuthorizationError(
            "action is not permitted",
            tenant_id=self.tenant_id,
            reason_code=self.reason.value,
            action=self.action.value,
        )


def allow(context: RequestContext, action: Action) -> Decision:
    return Decision(True, Reason.ALLOWED, action, str(context.tenant_id), context.acl_version)


def deny(context: RequestContext, action: Action, reason: Reason) -> Decision:
    return Decision(False, reason, action, str(context.tenant_id), context.acl_version)


__all__ = ["Decision", "Reason", "allow", "deny"]

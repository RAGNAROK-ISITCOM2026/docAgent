"""The only way a `platform_admin` reads tenant content: a tenant-authorized, time-boxed, logged
grant scoped to named documents. Expiry is enforced server-side; there is no renewal flag.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from docagent_shared import RequestContext, Role

from ..errors import ValidationFailed
from .permissions import Action

MAX_TTL = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class BreakglassGrant:
    grant_id: str
    tenant_id: str
    subject_user_id: str
    document_ids: frozenset[str]
    actions: frozenset[Action]
    granted_by: str
    expires_at: datetime
    revoked: bool = False

    def active_at(self, now: datetime) -> bool:
        return not self.revoked and now < self.expires_at


def issue(
    *,
    grant_id: str,
    tenant_id: str,
    subject_user_id: str,
    document_ids: frozenset[str],
    actions: frozenset[Action],
    granted_by: str,
    now: datetime,
    ttl: timedelta,
) -> BreakglassGrant:
    if ttl > MAX_TTL or ttl <= timedelta(0):
        raise ValidationFailed(
            "break-glass TTL outside the allowed window", setting="POLICY_BREAKGLASS_MAX_TTL"
        )
    if not document_ids:
        # A grant with no named document would be a tenant-wide key.
        raise ValidationFailed(
            "break-glass must name the documents it covers", field="document_ids"
        )
    return BreakglassGrant(
        grant_id=grant_id,
        tenant_id=tenant_id,
        subject_user_id=subject_user_id,
        document_ids=frozenset(document_ids),
        actions=frozenset(actions),
        granted_by=granted_by,
        expires_at=now + ttl,
    )


def covers(
    grant: BreakglassGrant,
    context: RequestContext,
    *,
    document_id: str,
    action: Action,
    now: datetime,
) -> bool:
    return (
        grant.active_at(now)
        and context.has_role(Role.PLATFORM_ADMIN)
        and grant.tenant_id == str(context.tenant_id)
        and grant.subject_user_id == context.user_id
        and document_id in grant.document_ids
        and action in grant.actions
    )


__all__ = ["MAX_TTL", "BreakglassGrant", "covers", "issue"]

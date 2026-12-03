"""Request-scoped identity and scope. Carried by every call; checked before and after any read."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, field_validator

from .errors import AuthorizationError
from .ids import CorrelationId, RunId, TenantId


class Role(StrEnum):
    PLATFORM_ADMIN = "platform_admin"
    TENANT_ADMIN = "tenant_admin"
    EDITOR = "editor"
    REVIEWER = "reviewer"
    READER = "reader"
    AUDITOR = "auditor"


# platform_admin is deliberately absent: it has no tenant content access without a
# tenant-authorized, time-boxed, logged exception, which this library does not grant.
CONTENT_ROLES: frozenset[Role] = frozenset(
    {Role.TENANT_ADMIN, Role.EDITOR, Role.REVIEWER, Role.READER, Role.AUDITOR}
)


class RequestContext(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: TenantId
    user_id: str
    roles: frozenset[Role]
    acl_version: str
    corpus_id: str
    run_id: RunId
    correlation_id: CorrelationId

    @field_validator("tenant_id", "user_id", "acl_version", "corpus_id", "run_id", "correlation_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty identifier")
        return value

    def has_role(self, role: Role) -> bool:
        return role in self.roles

    def requires(self, *roles: Role) -> None:
        """Any-of role check; raises AuthorizationError. platform_admin implies nothing."""
        if not roles:
            raise AuthorizationError("no role requirement supplied", tenant_id=self.tenant_id)
        if self.roles.isdisjoint(roles):
            # user_id is omitted: in some deployments it is an email, which must never be logged.
            raise AuthorizationError(
                "role requirement not met",
                tenant_id=self.tenant_id,
                run_id=self.run_id,
                correlation_id=self.correlation_id,
                required_any_of=sorted(role.value for role in roles),
            )

    def requires_content_access(self) -> None:
        """Gate on tenant content: platform_admin alone is refused here, by design."""
        self.requires(*sorted(CONTENT_ROLES))

    def cache_scope(self) -> str:
        """Mandatory Redis key prefix: tenant + user + ACL version + corpus. No scope, no cache."""
        return f"{self.tenant_id}:{self.user_id}:{self.acl_version}:{self.corpus_id}"

    def log_fields(self) -> dict[str, object]:
        """Identifier-only fields safe to attach to a log line."""
        return {
            "tenant_id": self.tenant_id,
            "corpus_id": self.corpus_id,
            "acl_version": self.acl_version,
            "run_id": self.run_id,
            "correlation_id": self.correlation_id,
            "role_count": len(self.roles),
        }


__all__ = ["CONTENT_ROLES", "RequestContext", "Role"]

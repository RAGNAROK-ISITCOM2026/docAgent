"""The trust boundary for identity.

`edge-auth` authenticates the browser and forwards the result inward. Those headers are accepted
**only** when the immediate peer is inside `API_TRUSTED_PROXY_CIDRS`. From anywhere else they are a
spoofing attempt: they are dropped, the request is refused, and the attempt is logged as a security
event.

What the proxy may assert is narrower than what the API needs, and the two must not be confused:

| header | trust statement |
| --- | --- |
| `Remote-User` / `Remote-Service` | **trusted from the proxy network.** The authenticated principal. |
| `Remote-Groups` | **trusted as an input, never as a decision.** Roles are re-derived here; an unknown group maps to nothing. |
| `X-Request-Id` | **trusted from the proxy network only.** Proxy-set and proxy-validated; re-validated here before it reaches a log line. |
| `Remote-Tenant` | **never trusted.** Tinyauth neither knows nor emits a tenant (`apps/edge-auth/tinyauth/groups.yml`: tenancy is "scoped to the tenants recorded for the account" and "granted by the API"). The tenant is resolved server-side from the principal through `TenantMembershipPort`; a header that disagrees with the recorded membership refuses the request. |
| `Remote-Acl-Version` | **never trusted.** The server-side `policy.acl_versions` registry owns it (`AclVersionSource` below). |
| `Remote-Email` / `Remote-Name` | **dropped.** An email is personal data and the API plane has no use for one. |
| `X-Correlation-Id` | **dropped.** The edge deletes it on ingress (`apps/edge-auth/policy/header-allowlist.md`), so a value arriving under that name can only have come from a client. |

Identity therefore resolves in two steps: `forwarded_principal()` is the synchronous header trust
check, and `resolve_identity()` turns the principal into a tenant-scoped identity by asking the
account stores. Neither step has a success path that invents a tenant.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from docagent_shared import Role

from ..errors import ApiError

HEADER_USER: Final = "remote-user"
HEADER_GROUPS: Final = "remote-groups"
HEADER_SERVICE: Final = "remote-service"
HEADER_REQUEST_ID: Final = "x-request-id"

# Headers whose *name* the API still recognises so it can refuse or drop them deliberately. They
# are not sources of truth: see the table in the module docstring.
HEADER_TENANT: Final = "remote-tenant"
HEADER_ACL_VERSION: Final = "remote-acl-version"
HEADER_CORRELATION: Final = "x-correlation-id"

# The identity the proxy is allowed to assert. `Remote-Tenant` and `Remote-Acl-Version` are
# deliberately absent: both are resolved server-side, so forwarding them would only create a
# second, weaker source for a value that already has an authoritative one.
FORWARDED_HEADERS: Final[frozenset[str]] = frozenset(
    {HEADER_USER, HEADER_GROUPS, HEADER_SERVICE, HEADER_REQUEST_ID}
)

# Removed from a request rather than merely ignored. An ignored header on a request that still gets
# served means some other code path decided who the caller was.
DROPPED_HEADERS: Final[frozenset[str]] = frozenset(
    {"remote-email", "remote-name", HEADER_TENANT, HEADER_ACL_VERSION, HEADER_CORRELATION}
)

# The server-side default when no ACL version registry is wired. It is not a client value: with no
# registry every tenant is at the initial version on the server too, so the comparison in
# `policy.acl.evaluate` stays server-value against server-value and a record stamped with any other
# version still denies.
INITIAL_ACL_VERSION: Final[str] = "0"

_ID_PATTERN: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# Mirrors the charset and bounds the edge enforces in
# `apps/edge-auth/caddy/snippets/identity.caddy` (seed_correlation_id). Bounded on purpose: an
# unconstrained value lands in log lines and metric labels.
_REQUEST_ID_PATTERN: Final = re.compile(r"^[A-Za-z0-9._-]{8,128}$")


class IdentityNotTrusted(ApiError):
    """Raised for an untrusted peer and for a missing or malformed forwarded identity alike."""

    code = "authorization_denied"
    http_status = 403


class TenantMembershipPort(Protocol):
    """Port over the account stores (`users` / `service_accounts` and `tenant_members`).

    The rows hold an organisation identifier and a pseudonymous principal id, no document content.
    Implemented against PostgreSQL in the deployment; a fake stands in for it in the suite, which
    is why this is a Protocol and not a DB call written inline.
    """

    async def tenants_for(self, principal: str) -> Sequence[str]:
        """Every tenant recorded for this principal. An unknown principal returns nothing, and
        nothing means the request is refused — never "any tenant" and never a default tenant."""
        ...


class AclVersionSource(Protocol):
    """Satisfied structurally by `policy.acl_versions.AclVersionRegistry`.

    Declared here rather than imported: `policy` already imports `core`, so importing `policy` back
    would be a cycle. Structural typing gives the same guarantee without one.
    """

    async def current(self, tenant_id: str) -> str: ...


class TrustedProxies:
    """The set of networks whose forwarded identity headers may be believed."""

    __slots__ = ("_networks",)

    def __init__(self, cidrs: tuple[str, ...] | list[str]) -> None:
        networks = []
        for cidr in cidrs:
            try:
                networks.append(ipaddress.ip_network(cidr, strict=False))
            except ValueError as exc:
                raise ValueError(f"not a network: {cidr!r}") from exc
        if not networks:
            raise ValueError("at least one trusted proxy network is required")
        self._networks = tuple(networks)

    def contains(self, peer: str | None) -> bool:
        if not peer:
            return False
        try:
            address = ipaddress.ip_address(peer.strip())
        except ValueError:
            return False
        # An IPv4-mapped IPv6 peer must be compared as IPv4, or a mapped proxy looks untrusted.
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        return any(address in network for network in self._networks)


@dataclass(frozen=True, slots=True)
class ForwardedPrincipal:
    """Everything the proxy is entitled to assert: who, and which groups. No tenant."""

    roles: frozenset[Role]
    user_id: str | None = None
    service_id: str | None = None
    # Kept only so a disagreement with the recorded membership can be refused loudly instead of
    # silently ignored. It is never the source of the tenant.
    claimed_tenant_id: str | None = None

    @property
    def principal(self) -> str:
        """Exactly one of user_id / service_id, mirroring `schemas/common/identity.json`."""
        principal = self.user_id or self.service_id
        assert principal is not None  # guaranteed by forwarded_principal()
        return principal


@dataclass(frozen=True, slots=True)
class ForwardedIdentity:
    """A principal bound to one tenant, with the ACL version the server holds for it."""

    tenant_id: str
    roles: frozenset[Role]
    acl_version: str
    user_id: str | None = None
    service_id: str | None = None

    @property
    def principal(self) -> str:
        principal = self.user_id or self.service_id
        assert principal is not None  # guaranteed by resolve_identity()
        return principal


def strip_forwarded_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Remove every identity header, for the path where the peer is not trusted."""
    removed = FORWARDED_HEADERS | DROPPED_HEADERS
    return {k: v for k, v in headers.items() if k.lower() not in removed}


def forwarded_principal(
    headers: Mapping[str, str],
    *,
    peer: str | None,
    trusted: TrustedProxies,
) -> ForwardedPrincipal:
    """Step 1: the header trust check. Derives the principal and its roles, or refuses.

    There is no anonymous success path, and no tenant is produced here: the proxy cannot assert one.
    """
    if not trusted.contains(peer):
        # Do not echo the headers: the point is that their content is not to be believed.
        raise IdentityNotTrusted(
            "identity headers refused from an untrusted peer", reason_code="untrusted_peer"
        )

    lowered = {key.lower(): value for key, value in headers.items()}
    user_id = (lowered.get(HEADER_USER) or "").strip()
    service_id = (lowered.get(HEADER_SERVICE) or "").strip()
    claimed_tenant_id = (lowered.get(HEADER_TENANT) or "").strip() or None

    if bool(user_id) == bool(service_id):
        # oneOf in the identity contract: a human caller or a machine caller, never both.
        raise IdentityNotTrusted("exactly one principal is required", reason_code="bad_principal")
    principal = user_id or service_id
    if not _ID_PATTERN.match(principal):
        raise IdentityNotTrusted("forwarded principal is malformed", reason_code="bad_principal")
    if "@" in principal:
        # An email is personal data and must never become an identifier in a log line.
        raise IdentityNotTrusted("principal must be pseudonymous", reason_code="bad_principal")

    roles = parse_roles(lowered.get(HEADER_GROUPS))
    if not roles:
        raise IdentityNotTrusted("no recognised role was forwarded", reason_code="no_role")

    if claimed_tenant_id is not None and not _ID_PATTERN.match(claimed_tenant_id):
        # A malformed claim is refused rather than dropped: it means something upstream is
        # injecting a header the edge is supposed to delete.
        raise IdentityNotTrusted("forwarded tenant is malformed", reason_code="bad_tenant")

    return ForwardedPrincipal(
        roles=roles,
        user_id=user_id or None,
        service_id=service_id or None,
        claimed_tenant_id=claimed_tenant_id,
    )


@dataclass(frozen=True, slots=True)
class InternalPrincipal:
    """A worker calling `/internal/v1`. A service, never a person, and never a tenant.

    There is no `roles` field on purpose. A worker holds no role from the role matrix: it reports
    facts about work the API already authorized when it created the job. The tenant comes from the
    job or run row the worker names, re-read under a tenant-scoped query — never from a header.
    """

    service_id: str


def internal_principal(
    headers: Mapping[str, str],
    *,
    peer: str | None,
    internal: TrustedProxies | None,
    allowed_service_ids: Sequence[str],
) -> InternalPrincipal:
    """The trust check for the service-to-service surface. Two independent gates, both mandatory.

    1. The peer must be inside `API_INTERNAL_PEER_CIDRS` — the worker network, which
       `Settings.__post_init__` refuses to let overlap `API_TRUSTED_PROXY_CIDRS`. A request that
       arrived through `edge-auth` is therefore outside it by construction, so the browser plane
       cannot reach these routes even if a reverse-proxy rule is missing or wrong.
    2. The principal must be a `Remote-Service` named in the per-surface allowlist, and
       `Remote-User` must be absent. A human identity here is refused, not downgraded: if a user
       could present themselves on this surface they would be writing worker callbacks.

    Both gates default to closed: no configured network and no configured service id refuse
    everything, which is why `/internal/v1` is off until an operator turns it on.
    """
    if internal is None:
        raise IdentityNotTrusted(
            "the internal surface is not configured", reason_code="internal_disabled"
        )
    if not internal.contains(peer):
        raise IdentityNotTrusted(
            "internal surface refused from a non-worker peer", reason_code="untrusted_peer"
        )

    lowered = {key.lower(): value for key, value in headers.items()}
    if (lowered.get(HEADER_USER) or "").strip():
        raise IdentityNotTrusted(
            "a user principal may not call the internal surface", reason_code="bad_principal"
        )
    service_id = (lowered.get(HEADER_SERVICE) or "").strip()
    if not service_id or not _ID_PATTERN.match(service_id):
        raise IdentityNotTrusted("forwarded service is malformed", reason_code="bad_principal")
    if service_id not in set(allowed_service_ids):
        # An allowlist, per surface: the OCR worker cannot post agent run callbacks and the agent
        # worker cannot post OCR results, even though both are trusted services.
        raise IdentityNotTrusted(
            "service is not allowed on this surface", reason_code="service_not_allowed"
        )
    return InternalPrincipal(service_id=service_id)


async def resolve_identity(
    principal: ForwardedPrincipal,
    *,
    memberships: TenantMembershipPort,
    acl_versions: AclVersionSource | None = None,
    requested_tenant: str | None = None,
) -> ForwardedIdentity:
    """Step 2: bind the principal to one tenant from its **recorded** membership.

    `requested_tenant` lets a route select among several memberships (a path segment, say). It is a
    selector checked against the membership set, never an authority: a value outside the set
    refuses, exactly as the forwarded claim does.
    """
    try:
        recorded = tuple(await memberships.tenants_for(principal.principal))
    except IdentityNotTrusted:
        raise
    except Exception as exc:
        # The account store could not answer, so the caller's tenancy is unknown. Unknown denies.
        raise IdentityNotTrusted(
            "tenant membership could not be resolved", reason_code="membership_unavailable"
        ) from exc

    if not recorded:
        # A principal the edge authenticated but the platform has no tenancy for. There is no
        # default tenant to fall back to, and inventing one would cross a tenant boundary.
        raise IdentityNotTrusted(
            "principal has no recorded tenant membership", reason_code="no_tenant_membership"
        )

    selector = requested_tenant or principal.claimed_tenant_id
    if selector is not None:
        if selector not in recorded:
            raise IdentityNotTrusted(
                "requested tenant is not recorded for this principal",
                reason_code="tenant_not_member",
            )
        tenant_id = selector
    elif len(set(recorded)) == 1:
        tenant_id = recorded[0]
    else:
        # Several memberships and nothing selecting one. Picking the first would silently decide
        # which tenant's data the caller reads.
        raise IdentityNotTrusted(
            "principal is a member of several tenants and none was selected",
            reason_code="tenant_ambiguous",
        )

    acl_version = INITIAL_ACL_VERSION
    if acl_versions is not None:
        acl_version = await acl_versions.current(tenant_id)

    return ForwardedIdentity(
        tenant_id=tenant_id,
        roles=principal.roles,
        acl_version=acl_version,
        user_id=principal.user_id,
        service_id=principal.service_id,
    )


def parse_roles(raw: str | None) -> frozenset[Role]:
    """Unknown groups are ignored rather than mapped to something: least privilege by default."""
    if not raw:
        return frozenset()
    roles: set[Role] = set()
    for part in raw.replace(";", ",").split(","):
        candidate = part.strip().lower()
        try:
            roles.add(Role(candidate))
        except ValueError:
            continue
    return frozenset(roles)


def normalise_correlation_id(raw: str | None, *, fallback: str) -> str:
    """Validate a correlation id, or replace it. A malformed value is never echoed."""
    if raw and _REQUEST_ID_PATTERN.match(raw.strip()):
        return raw.strip()
    return fallback


def trusted_correlation_id(
    headers: Mapping[str, str],
    *,
    peer: str | None,
    trusted: TrustedProxies,
    fallback: str,
) -> str:
    """The correlation id for this request chain.

    Honoured only from `X-Request-Id`, only from the proxy network, and only after re-validating
    the charset the proxy claims to enforce. `X-Correlation-Id` is never read: the edge deletes it
    on ingress, so a value under that name came from a client. Anything else generates a fresh id,
    so the chain is never severed silently by an absent header.
    """
    if not trusted.contains(peer):
        return fallback
    lowered = {key.lower(): value for key, value in headers.items()}
    return normalise_correlation_id(lowered.get(HEADER_REQUEST_ID), fallback=fallback)


__all__ = [
    "DROPPED_HEADERS",
    "FORWARDED_HEADERS",
    "HEADER_ACL_VERSION",
    "HEADER_CORRELATION",
    "HEADER_GROUPS",
    "HEADER_REQUEST_ID",
    "HEADER_SERVICE",
    "HEADER_TENANT",
    "HEADER_USER",
    "INITIAL_ACL_VERSION",
    "AclVersionSource",
    "ForwardedIdentity",
    "ForwardedPrincipal",
    "IdentityNotTrusted",
    "InternalPrincipal",
    "TenantMembershipPort",
    "TrustedProxies",
    "forwarded_principal",
    "internal_principal",
    "normalise_correlation_id",
    "parse_roles",
    "resolve_identity",
    "strip_forwarded_headers",
    "trusted_correlation_id",
]

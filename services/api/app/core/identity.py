"""The trust boundary for identity.

`edge-auth` authenticates the browser and forwards the result as `Remote-*` headers. Those headers
are accepted **only** when the immediate peer is inside `API_TRUSTED_PROXY_CIDRS`. From anywhere
else they are a spoofing attempt: they are dropped, the request is refused, and the attempt is
logged as a security event. Roles are re-derived here from the forwarded group list — a role the
client claims is never honoured.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from docagent_shared import Role

from ..errors import ApiError

HEADER_USER: Final = "remote-user"
HEADER_GROUPS: Final = "remote-groups"
HEADER_TENANT: Final = "remote-tenant"
HEADER_ACL_VERSION: Final = "remote-acl-version"
HEADER_SERVICE: Final = "remote-service"
HEADER_CORRELATION: Final = "x-correlation-id"

# `Remote-Email` and `Remote-Name` are deliberately absent from every consumer below: an email is
# personal data, and the API plane has no use for one.
FORWARDED_HEADERS: Final[frozenset[str]] = frozenset(
    {HEADER_USER, HEADER_GROUPS, HEADER_TENANT, HEADER_ACL_VERSION, HEADER_SERVICE}
)
DROPPED_HEADERS: Final[frozenset[str]] = frozenset({"remote-email", "remote-name"})

_ID_PATTERN: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CORRELATION_PATTERN: Final = re.compile(r"^[A-Za-z0-9_.:-]{8,64}$")


class IdentityNotTrusted(ApiError):
    """Raised for an untrusted peer and for a missing or malformed forwarded identity alike."""

    code = "authorization_denied"
    http_status = 403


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
class ForwardedIdentity:
    tenant_id: str
    roles: frozenset[Role]
    acl_version: str
    user_id: str | None = None
    service_id: str | None = None

    @property
    def principal(self) -> str:
        """Exactly one of user_id / service_id, mirroring `schemas/common/identity.json`."""
        principal = self.user_id or self.service_id
        assert principal is not None  # guaranteed by forwarded_identity()
        return principal


def strip_forwarded_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Remove every identity header, for the path where the peer is not trusted."""
    removed = FORWARDED_HEADERS | DROPPED_HEADERS
    return {k: v for k, v in headers.items() if k.lower() not in removed}


def forwarded_identity(
    headers: Mapping[str, str],
    *,
    peer: str | None,
    trusted: TrustedProxies,
) -> ForwardedIdentity:
    """Derive the identity, or refuse. There is no anonymous success path."""
    if not trusted.contains(peer):
        # Do not echo the headers: the point is that their content is not to be believed.
        raise IdentityNotTrusted(
            "identity headers refused from an untrusted peer", reason_code="untrusted_peer"
        )

    lowered = {key.lower(): value for key, value in headers.items()}
    tenant_id = (lowered.get(HEADER_TENANT) or "").strip()
    user_id = (lowered.get(HEADER_USER) or "").strip()
    service_id = (lowered.get(HEADER_SERVICE) or "").strip()
    acl_version = (lowered.get(HEADER_ACL_VERSION) or "").strip() or "0"

    if not _ID_PATTERN.match(tenant_id):
        raise IdentityNotTrusted(
            "forwarded tenant is missing or malformed", reason_code="bad_tenant"
        )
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

    return ForwardedIdentity(
        tenant_id=tenant_id,
        roles=roles,
        acl_version=acl_version,
        user_id=user_id or None,
        service_id=service_id or None,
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
    """A client may propose a correlation id; a malformed one is replaced, never echoed."""
    if raw and _CORRELATION_PATTERN.match(raw.strip()):
        return raw.strip()
    return fallback


__all__ = [
    "DROPPED_HEADERS",
    "FORWARDED_HEADERS",
    "HEADER_ACL_VERSION",
    "HEADER_CORRELATION",
    "HEADER_GROUPS",
    "HEADER_SERVICE",
    "HEADER_TENANT",
    "HEADER_USER",
    "ForwardedIdentity",
    "IdentityNotTrusted",
    "TrustedProxies",
    "forwarded_identity",
    "normalise_correlation_id",
    "parse_roles",
    "strip_forwarded_headers",
]

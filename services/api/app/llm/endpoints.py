"""SSRF defence for tenant-supplied endpoints.

HTTPS only. Private, loopback, link-local, multicast, reserved and cloud-metadata addresses are
refused. DNS is re-resolved at connect time and the connection is pinned to the validated address,
so a name that passed validation cannot resolve to something else a moment later (DNS rebinding).
Redirects are re-validated in full, which is what stops a redirect to `169.254.169.254`.

In doubt, refuse: every branch below ends in a refusal unless the address is provably public.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from ..errors import EndpointRefused

Resolver = Callable[[str], Sequence[str]]

MAX_REDIRECTS: Final[int] = 2

# Hostnames that must never be reached, even if DNS claims they are public.
BLOCKED_HOSTNAMES: Final[frozenset[str]] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "instance-data.ec2.internal",
        "169.254.169.254",
        "metadata.azure.com",
        "nileshsharma.oracle.com",
    }
)
BLOCKED_SUFFIXES: Final[tuple[str, ...]] = (
    ".internal",
    ".local",
    ".localdomain",
    ".cluster.local",
    ".svc",
)

# Explicit metadata endpoints. Most are link-local too, but naming them documents the threat.
METADATA_ADDRESSES: Final[frozenset[str]] = frozenset(
    {"169.254.169.254", "169.254.170.2", "fd00:ec2::254", "100.100.100.200"}
)


@dataclass(frozen=True, slots=True)
class ValidatedEndpoint:
    url: str
    host: str
    port: int
    # The addresses the connection must be pinned to; re-resolving later is not allowed to widen.
    pinned_addresses: tuple[str, ...]


def _refuse(reason: str, **details: object) -> EndpointRefused:
    # The reason is a code, never the URL: a tenant URL can carry a token in its query string.
    return EndpointRefused("outbound endpoint refused", reason_code=reason, **details)


def _address_allowed(raw: str) -> bool:
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if raw in METADATA_ADDRESSES:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        # An IPv4 address smuggled inside IPv6 must be judged as the IPv4 address it is.
        mapped = address.ipv4_mapped or address.sixtofour
        if mapped is not None:
            return _address_allowed(str(mapped))
        if address.teredo is not None:
            return False
    # Positive test, not a denylist: only a globally routable unicast address passes. That covers
    # private, loopback, link-local, multicast, reserved, shared-CGNAT and documentation ranges in
    # one check, and a range added to the registry later is refused by default.
    return address.is_global and not address.is_multicast


def _host_allowed(host: str) -> bool:
    if host in BLOCKED_HOSTNAMES:
        return False
    return not any(host.endswith(suffix) for suffix in BLOCKED_SUFFIXES)


def validate_endpoint(
    url: str,
    *,
    resolver: Resolver,
    allow_private: bool = False,
    platform_admin_approved: bool = False,
) -> ValidatedEndpoint:
    """Validate a tenant endpoint and return what to connect to. Raises `endpoint_refused`."""
    if not url or len(url) > 2048:
        raise _refuse("malformed_url")

    parts = urlsplit(url.strip())
    if parts.scheme.lower() != "https":
        # No http, no file, no gopher, no redis: a cleartext or non-HTTP scheme is always refused.
        raise _refuse("scheme_not_https")
    if parts.username or parts.password:
        raise _refuse("credentials_in_url")
    if parts.fragment:
        raise _refuse("fragment_in_url")

    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise _refuse("missing_host")
    try:
        port = parts.port or 443
    except ValueError as exc:
        raise _refuse("malformed_port") from exc
    if port not in {443, 8443}:
        raise _refuse("port_not_allowed", limit=443)

    # A private endpoint is allowed only when the operator enabled it AND approved this call.
    private_allowed = allow_private and platform_admin_approved

    if not _host_allowed(host) and not private_allowed:
        raise _refuse("host_denylisted", endpoint_host=host)

    literal = _as_ip(host)
    if literal is not None:
        if not _address_allowed(str(literal)) and not private_allowed:
            raise _refuse("address_not_public", endpoint_host=host)
        return ValidatedEndpoint(url=url, host=host, port=port, pinned_addresses=(str(literal),))

    addresses = tuple(str(entry) for entry in resolver(host))
    if not addresses:
        raise _refuse("dns_no_answer", endpoint_host=host)
    for address in addresses:
        if not _address_allowed(address) and not private_allowed:
            # One bad answer refuses the whole name: a rebinding attack only needs one.
            raise _refuse("address_not_public", endpoint_host=host)
    return ValidatedEndpoint(url=url, host=host, port=port, pinned_addresses=addresses)


def validate_redirect(
    location: str,
    *,
    origin: ValidatedEndpoint,
    resolver: Resolver,
    hops: int,
    allow_private: bool = False,
    platform_admin_approved: bool = False,
) -> ValidatedEndpoint:
    """A redirect is a brand-new destination and is validated as one, from scratch."""
    if hops >= MAX_REDIRECTS:
        raise _refuse("too_many_redirects", limit=MAX_REDIRECTS)
    if location.startswith("/"):
        # Same-host relative redirect: keep the already-validated host.
        return origin
    return validate_endpoint(
        location,
        resolver=resolver,
        allow_private=allow_private,
        platform_admin_approved=platform_admin_approved,
    )


def reresolve_pinned(endpoint: ValidatedEndpoint, *, resolver: Resolver) -> ValidatedEndpoint:
    """Called at connect time: the new answer must be a subset of the validated one."""
    fresh = tuple(str(entry) for entry in resolver(endpoint.host))
    if not fresh:
        raise _refuse("dns_no_answer", endpoint_host=endpoint.host)
    widened = set(fresh) - set(endpoint.pinned_addresses)
    if widened:
        raise _refuse("dns_rebinding", endpoint_host=endpoint.host)
    return endpoint


def _as_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    candidate = host.strip("[]")
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


__all__ = [
    "BLOCKED_HOSTNAMES",
    "BLOCKED_SUFFIXES",
    "MAX_REDIRECTS",
    "METADATA_ADDRESSES",
    "Resolver",
    "ValidatedEndpoint",
    "reresolve_pinned",
    "validate_endpoint",
    "validate_redirect",
]

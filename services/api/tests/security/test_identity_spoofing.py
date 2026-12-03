"""Identity headers are believed only from the proxy network.

A client-supplied `Remote-*` header is a spoofing attempt: the request is refused, the headers are
dropped rather than ignored, and the attempt is a security event.
"""

from __future__ import annotations

import asyncio

import pytest
from docagent_shared import Role

from app.core.identity import (
    ForwardedPrincipal,
    IdentityNotTrusted,
    TrustedProxies,
    forwarded_principal,
    normalise_correlation_id,
    parse_roles,
    resolve_identity,
    strip_forwarded_headers,
)

TRUSTED = TrustedProxies(("10.20.0.0/24", "2001:db8::/32"))
GOOD_HEADERS = {
    "Remote-User": "user-1",
    "Remote-Groups": "reader,editor",
    "Remote-Tenant": "tenant-a",
    "Remote-Acl-Version": "7",
}


class _Memberships:
    """Stands in for the account store. `()` means the platform records no tenancy."""

    def __init__(self, tenants: tuple[str, ...] = ("tenant-a",)) -> None:
        self._tenants = tenants

    async def tenants_for(self, principal: str) -> tuple[str, ...]:
        return self._tenants


def test_identity_from_the_trusted_proxy_is_accepted() -> None:
    # Step 1 yields only what the proxy may assert: who, and which groups. No tenant, and no ACL
    # version — the claim is kept solely so a disagreement can be refused loudly later.
    principal = forwarded_principal(GOOD_HEADERS, peer="10.20.0.5", trusted=TRUSTED)
    assert principal == ForwardedPrincipal(
        roles=frozenset({Role.READER, Role.EDITOR}),
        user_id="user-1",
        claimed_tenant_id="tenant-a",
    )


def test_the_tenant_comes_from_recorded_membership_not_from_the_header() -> None:
    principal = forwarded_principal(GOOD_HEADERS, peer="10.20.0.5", trusted=TRUSTED)
    identity = asyncio.run(resolve_identity(principal, memberships=_Memberships()))
    assert identity.tenant_id == "tenant-a"
    # Nothing forwarded the version, so it is the server's initial value, not a client's.
    assert identity.acl_version == "0"


def test_a_principal_with_no_recorded_membership_is_refused() -> None:
    # The stronger form of the old "missing tenant is refused": the edge may authenticate someone
    # the platform has no tenancy for, and there is no default tenant to fall back to.
    principal = forwarded_principal(GOOD_HEADERS, peer="10.20.0.5", trusted=TRUSTED)
    with pytest.raises(IdentityNotTrusted) as excinfo:
        asyncio.run(resolve_identity(principal, memberships=_Memberships(())))
    assert excinfo.value.details["reason_code"] == "no_tenant_membership"


def test_a_claimed_tenant_outside_the_membership_is_refused() -> None:
    headers = {**GOOD_HEADERS, "Remote-Tenant": "tenant-b"}
    principal = forwarded_principal(headers, peer="10.20.0.5", trusted=TRUSTED)
    with pytest.raises(IdentityNotTrusted) as excinfo:
        asyncio.run(resolve_identity(principal, memberships=_Memberships()))
    assert excinfo.value.details["reason_code"] == "tenant_not_member"


@pytest.mark.parametrize("peer", ["203.0.113.9", "127.0.0.1", "10.20.1.5", None, "", "not-an-ip"])
def test_identity_from_anywhere_else_is_refused(peer: str | None) -> None:
    with pytest.raises(IdentityNotTrusted) as excinfo:
        forwarded_principal(GOOD_HEADERS, peer=peer, trusted=TRUSTED)
    assert excinfo.value.details["reason_code"] == "untrusted_peer"


def test_ipv4_mapped_proxy_is_recognised() -> None:
    principal = forwarded_principal(GOOD_HEADERS, peer="::ffff:10.20.0.5", trusted=TRUSTED)
    assert principal.principal == "user-1"


def test_a_missing_tenant_header_is_no_longer_an_error() -> None:
    # The edge is not expected to send one: `Remote-Tenant` is dropped at the boundary and the
    # tenant is resolved from recorded membership instead. Absence is therefore normal, and the
    # refusal moved to `resolve_identity` — see the two membership tests above.
    headers = {key: value for key, value in GOOD_HEADERS.items() if key != "Remote-Tenant"}
    principal = forwarded_principal(headers, peer="10.20.0.5", trusted=TRUSTED)
    assert principal.claimed_tenant_id is None
    assert principal.principal == "user-1"


def test_both_user_and_service_is_refused() -> None:
    headers = {**GOOD_HEADERS, "Remote-Service": "svc-ocr"}
    with pytest.raises(IdentityNotTrusted) as excinfo:
        forwarded_principal(headers, peer="10.20.0.5", trusted=TRUSTED)
    assert excinfo.value.details["reason_code"] == "bad_principal"


def test_email_as_principal_is_refused() -> None:
    headers = {**GOOD_HEADERS, "Remote-User": "jane.doe@example.com"}
    with pytest.raises(IdentityNotTrusted):
        forwarded_principal(headers, peer="10.20.0.5", trusted=TRUSTED)


def test_no_recognised_role_is_refused() -> None:
    headers = {**GOOD_HEADERS, "Remote-Groups": "sysadmin,wheel"}
    with pytest.raises(IdentityNotTrusted) as excinfo:
        forwarded_principal(headers, peer="10.20.0.5", trusted=TRUSTED)
    assert excinfo.value.details["reason_code"] == "no_role"


def test_unknown_groups_are_ignored_not_mapped() -> None:
    assert parse_roles("reader,sysadmin,root") == frozenset({Role.READER})


def test_a_claimed_role_cannot_be_invented_by_the_client() -> None:
    # The client may send anything; only values that are real roles survive, and only from the
    # trusted peer. There is no path where an arbitrary string becomes a privilege.
    assert parse_roles("platform_admin; tenant_admin") == frozenset(
        {Role.PLATFORM_ADMIN, Role.TENANT_ADMIN}
    )
    with pytest.raises(IdentityNotTrusted):
        forwarded_principal(
            {**GOOD_HEADERS, "Remote-Groups": "tenant_admin"},
            peer="203.0.113.9",
            trusted=TRUSTED,
        )


def test_personal_headers_are_stripped_not_merely_unused() -> None:
    headers = {**GOOD_HEADERS, "Remote-Email": "jane.doe@example.com", "Accept": "application/json"}
    stripped = strip_forwarded_headers(headers)
    assert set(stripped) == {"Accept"}


def test_no_trusted_network_is_a_configuration_error() -> None:
    with pytest.raises(ValueError):
        TrustedProxies(())


def test_malformed_correlation_id_is_replaced_not_echoed() -> None:
    assert normalise_correlation_id("<script>alert(1)</script>", fallback="cid-generated") == (
        "cid-generated"
    )
    assert normalise_correlation_id("cid-0123456789", fallback="x") == "cid-0123456789"

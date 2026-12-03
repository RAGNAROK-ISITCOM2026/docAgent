"""Identity headers are believed only from the proxy network.

A client-supplied `Remote-*` header is a spoofing attempt: the request is refused, the headers are
dropped rather than ignored, and the attempt is a security event.
"""

from __future__ import annotations

import pytest
from docagent_shared import Role

from app.core.identity import (
    ForwardedIdentity,
    IdentityNotTrusted,
    TrustedProxies,
    forwarded_identity,
    normalise_correlation_id,
    parse_roles,
    strip_forwarded_headers,
)

TRUSTED = TrustedProxies(("10.20.0.0/24", "2001:db8::/32"))
GOOD_HEADERS = {
    "Remote-User": "user-1",
    "Remote-Groups": "reader,editor",
    "Remote-Tenant": "tenant-a",
    "Remote-Acl-Version": "7",
}


def test_identity_from_the_trusted_proxy_is_accepted() -> None:
    identity = forwarded_identity(GOOD_HEADERS, peer="10.20.0.5", trusted=TRUSTED)
    assert identity == ForwardedIdentity(
        tenant_id="tenant-a",
        roles=frozenset({Role.READER, Role.EDITOR}),
        acl_version="7",
        user_id="user-1",
    )


@pytest.mark.parametrize("peer", ["203.0.113.9", "127.0.0.1", "10.20.1.5", None, "", "not-an-ip"])
def test_identity_from_anywhere_else_is_refused(peer: str | None) -> None:
    with pytest.raises(IdentityNotTrusted) as excinfo:
        forwarded_identity(GOOD_HEADERS, peer=peer, trusted=TRUSTED)
    assert excinfo.value.details["reason_code"] == "untrusted_peer"


def test_ipv4_mapped_proxy_is_recognised() -> None:
    identity = forwarded_identity(GOOD_HEADERS, peer="::ffff:10.20.0.5", trusted=TRUSTED)
    assert identity.tenant_id == "tenant-a"


def test_missing_tenant_is_refused() -> None:
    headers = {key: value for key, value in GOOD_HEADERS.items() if key != "Remote-Tenant"}
    with pytest.raises(IdentityNotTrusted):
        forwarded_identity(headers, peer="10.20.0.5", trusted=TRUSTED)


def test_both_user_and_service_is_refused() -> None:
    headers = {**GOOD_HEADERS, "Remote-Service": "svc-ocr"}
    with pytest.raises(IdentityNotTrusted) as excinfo:
        forwarded_identity(headers, peer="10.20.0.5", trusted=TRUSTED)
    assert excinfo.value.details["reason_code"] == "bad_principal"


def test_email_as_principal_is_refused() -> None:
    headers = {**GOOD_HEADERS, "Remote-User": "jane.doe@example.com"}
    with pytest.raises(IdentityNotTrusted):
        forwarded_identity(headers, peer="10.20.0.5", trusted=TRUSTED)


def test_no_recognised_role_is_refused() -> None:
    headers = {**GOOD_HEADERS, "Remote-Groups": "sysadmin,wheel"}
    with pytest.raises(IdentityNotTrusted) as excinfo:
        forwarded_identity(headers, peer="10.20.0.5", trusted=TRUSTED)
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
        forwarded_identity(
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

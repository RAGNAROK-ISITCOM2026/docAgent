"""Identity at the transport boundary: what the edge may assert, and from where.

`core/identity.py`'s module docstring is a per-header trust table. This module tests that table
as written, over HTTP, rather than the paraphrase of it that circulated in an audit:

  Remote-User / Remote-Service   trusted from the proxy network -- the authenticated principal
  Remote-Groups                  trusted as an INPUT; roles are re-derived, unknown maps to none
  X-Request-Id                   trusted from the proxy network only, and re-validated here
  Remote-Tenant                  NEVER trusted. In `DROPPED_HEADERS` by design: the tenant is
                                 resolved server-side through `TenantMembershipPort`. It is read
                                 only as a *claim*, so a disagreement refuses loudly.
  Remote-Acl-Version             NEVER trusted. `policy.acl_versions` owns it.
  Remote-Email / Remote-Name     dropped. An email is personal data.
  X-Correlation-Id               dropped. The edge deletes it, so a value here came from a client.

The audit claimed the edge must start forwarding `Remote-Tenant`. It must not, and these tests
are what keeps someone from "fixing" that.
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from transport_harness import (
    EDGE_PEER,
    OUTSIDE_PEER,
    TENANT_A,
    TENANT_B,
    build_app,
    edge_headers,
    make_client,
)

from app.core.identity import (
    DROPPED_HEADERS,
    FORWARDED_HEADERS,
    HEADER_ACL_VERSION,
    HEADER_CORRELATION,
    HEADER_TENANT,
)

PROBE = "/api/v1/documents"


# --- the two header sets, as declared --------------------------------------------------------


def test_forwarded_headers_is_exactly_the_four_the_edge_sends() -> None:
    """The set the proxy may assert. Growing it is a trust decision, not a refactor."""
    assert FORWARDED_HEADERS == frozenset(
        {"remote-user", "remote-groups", "remote-service", "x-request-id"}
    )


def test_tenant_and_acl_version_are_dropped_by_design() -> None:
    """Both are resolved server-side; forwarding either would create a second, weaker source."""
    assert HEADER_TENANT in DROPPED_HEADERS
    assert HEADER_ACL_VERSION in DROPPED_HEADERS
    assert HEADER_CORRELATION in DROPPED_HEADERS
    assert {"remote-email", "remote-name"} <= DROPPED_HEADERS
    # The two sets must stay disjoint: a header cannot be both believed and discarded.
    assert not (FORWARDED_HEADERS & DROPPED_HEADERS)


# --- the peer gate ---------------------------------------------------------------------------


def test_an_untrusted_peer_is_refused_even_with_a_perfect_identity(
    outside_client: TestClient,
) -> None:
    """`IdentityNotTrusted(untrusted_peer)`: the headers are not believed, so nothing is read."""
    response = outside_client.get(PROBE, headers=edge_headers())

    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "authorization_denied"
    assert body["details"]["reason_code"] == "untrusted_peer"
    assert body["retryable"] is False


def test_the_refusal_does_not_echo_the_headers_it_refused(outside_client: TestClient) -> None:
    """The point of the refusal is that the content is not to be believed; echoing it leaks."""
    response = outside_client.get(
        PROBE, headers=edge_headers(user="user-1", groups="platform_admin")
    )

    text = response.text
    assert "user-1" not in text
    assert "platform_admin" not in text


def test_a_trusted_peer_with_no_identity_at_all_is_refused(client: TestClient) -> None:
    """There is no anonymous success path on an authenticated route."""
    response = client.get(PROBE)

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "bad_principal"


def test_a_user_and_a_service_together_are_refused(client: TestClient) -> None:
    """`oneOf` in the identity contract: a human caller or a machine caller, never both."""
    response = client.get(
        PROBE, headers={"Remote-User": "user-1", "Remote-Service": "svc", "Remote-Groups": "reader"}
    )

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "bad_principal"


def test_a_principal_that_looks_like_an_email_is_refused(client: TestClient) -> None:
    """An email is personal data and must never become an identifier in a log line."""
    response = client.get(PROBE, headers=edge_headers(user="person@example.test"))

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "bad_principal"
    assert "person@example.test" not in response.text


def test_no_recognised_group_is_refused_rather_than_given_a_default_role(
    client: TestClient,
) -> None:
    """Unknown groups map to nothing, and nothing is a refusal -- never a reader fallback."""
    response = client.get(PROBE, headers=edge_headers(groups="wheel,sudo,administrators"))

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "no_role"


# --- the tenant is server-side ---------------------------------------------------------------


def test_a_principal_with_no_recorded_membership_is_refused(client: TestClient) -> None:
    """There is no default tenant to fall back to; inventing one crosses a tenant boundary."""
    response = client.get(PROBE, headers=edge_headers(user="user-unknown"))

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "no_tenant_membership"


def test_remote_tenant_naming_another_tenant_is_refused_not_ignored(client: TestClient) -> None:
    """The header is a claim, never an authority. A claim outside the membership set refuses.

    This is the precise sense in which `Remote-Tenant` is "never trusted": it cannot *select* a
    tenant the server has not recorded, and a disagreement is refused loudly rather than
    silently dropped -- a dropped header on a request that still gets served would mean some
    other code path decided who the caller was.
    """
    response = client.get(PROBE, headers=edge_headers(**{"Remote-Tenant": TENANT_B}))

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "tenant_not_member"


def test_a_malformed_remote_tenant_is_refused(client: TestClient) -> None:
    """Something upstream is injecting a header the edge is supposed to delete."""
    response = client.get(PROBE, headers=edge_headers(**{"Remote-Tenant": "not a tenant id!"}))

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "bad_tenant"


def test_several_memberships_and_no_selector_refuses_rather_than_picking_one(
    client: TestClient,
) -> None:
    """Picking the first would silently decide which tenant's data the caller reads."""
    response = client.get(PROBE, headers=edge_headers(user="user-multi"))

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "tenant_ambiguous"


def test_remote_tenant_may_select_among_recorded_memberships(client: TestClient) -> None:
    """A selector checked against the membership set. It narrows; it never grants."""
    response = client.get(
        PROBE, headers=edge_headers(user="user-multi", **{"Remote-Tenant": TENANT_B})
    )

    assert response.status_code == 200


def test_remote_acl_version_cannot_move_the_acl_version(client: TestClient) -> None:
    """The registry owns it. A header claiming version 99 changes nothing about the request."""
    with_header = client.get(PROBE, headers=edge_headers(**{"Remote-Acl-Version": "99"}))
    without = client.get(PROBE, headers=edge_headers())

    assert with_header.status_code == without.status_code == 200
    assert with_header.json() == without.json()


def test_an_unwired_membership_source_refuses_every_authenticated_request() -> None:
    """Fail closed: with no account source the platform cannot say which tenant this is."""
    app = build_app()
    del app.state.tenant_memberships
    response = make_client(app).get(PROBE, headers=edge_headers())

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "no_membership_source"


# --- the correlation id ----------------------------------------------------------------------


def test_x_request_id_is_honoured_from_the_proxy_network(client: TestClient) -> None:
    """The edge seeds it; the chain survives the hop. (SHARED-FACTS false claim #2.)"""
    seeded = "req-0123456789abcdef"
    response = client.get(PROBE, headers=edge_headers(**{"X-Request-Id": seeded}))

    assert response.status_code == 200
    assert response.headers.get("x-correlation-id") in (None, seeded)
    # The refusal path is where the id is observable in the body, so assert it there too.
    refused = client.get(PROBE, headers={"X-Request-Id": seeded, "Remote-Groups": "reader"})
    assert refused.json()["correlation_id"] == seeded


def test_x_request_id_from_an_untrusted_peer_is_replaced(outside_client: TestClient) -> None:
    """Reading it before the peer check would let any client set the audit key."""
    attacker = "req-aaaaaaaaaaaaaaaa"
    response = outside_client.get(PROBE, headers=edge_headers(**{"X-Request-Id": attacker}))

    assert response.status_code == 403
    assert response.json()["correlation_id"] != attacker


def test_a_malformed_x_request_id_is_replaced_rather_than_echoed(client: TestClient) -> None:
    """A malformed value is never echoed: it lands in log lines and metric labels."""
    response = client.get(PROBE, headers={"X-Request-Id": "short", "Remote-Groups": "reader"})

    assert response.json()["correlation_id"] != "short"


def test_x_correlation_id_is_never_read(client: TestClient) -> None:
    """The edge deletes it on ingress, so a value under that name came from a client."""
    planted = "cid-deadbeefdeadbeef"
    response = client.get(PROBE, headers={"X-Correlation-Id": planted, "Remote-Groups": "reader"})

    assert response.json()["correlation_id"] != planted


def test_every_response_carries_a_correlation_id_the_server_chose(client: TestClient) -> None:
    """A refusal is still auditable: the envelope always carries an id, generated if need be."""
    response = client.get(PROBE, headers={"Remote-Groups": "reader"})

    correlation_id = response.json()["correlation_id"]
    assert correlation_id and correlation_id != "unbound"
    assert response.headers["x-correlation-id"] == correlation_id


def test_two_requests_without_a_seeded_id_get_different_ids(client: TestClient) -> None:
    """A fresh id per request chain, so one request cannot be mistaken for another."""
    first = client.get(PROBE, headers={"Remote-Groups": "reader"}).json()["correlation_id"]
    second = client.get(PROBE, headers={"Remote-Groups": "reader"}).json()["correlation_id"]

    assert first != second


# --- the peer set itself ---------------------------------------------------------------------


def test_an_ipv4_mapped_ipv6_proxy_is_still_trusted() -> None:
    """A mapped proxy address must not read as untrusted; the comparison unwraps it."""
    app = build_app()
    client = make_client(app, peer=(f"::ffff:{EDGE_PEER[0]}", 51000))

    assert client.get(PROBE, headers=edge_headers()).status_code == 200


def test_the_edge_peer_is_trusted_and_the_outside_peer_is_not() -> None:
    """The fixture's own premise, asserted rather than assumed."""
    app = build_app()

    assert make_client(app, peer=EDGE_PEER).get(PROBE, headers=edge_headers()).status_code == 200
    assert make_client(app, peer=OUTSIDE_PEER).get(PROBE, headers=edge_headers()).status_code == 403


def test_the_resolved_tenant_is_the_recorded_one(client: TestClient) -> None:
    """user-1 is recorded against tenant-a only, and that is the tenant the request runs as."""
    response = client.post(
        "/api/v1/privacy/rights-requests",
        json={"kind": "access", "scope": "subject", "subject_ref": "subject-1"},
        headers=edge_headers(**{"Idempotency-Key": "identity-tenant-probe"}),
    )

    assert response.status_code == 202
    # Read it back as tenant-b's user: a different tenant must not see it.
    other = client.get(
        f"/api/v1/privacy/rights-requests/{response.json()['request_id']}",
        headers=edge_headers(user="user-b"),
    )
    assert other.status_code == 404
    assert TENANT_A not in other.text

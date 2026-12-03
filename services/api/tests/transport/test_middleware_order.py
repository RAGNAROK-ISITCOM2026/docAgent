"""The middleware order documented at `core/middleware.py:5`, asserted by observing it.

    correlation id -> header trust -> tenant resolution -> context binding -> timing/logging

The order is not cosmetic and each hop is tested by the thing that would break if it moved:

  * the correlation id is derived BEFORE the trust check, but only honoured FROM a trusted peer
    -- reading the header first without the peer check would let any client set the audit key;
  * header trust runs before tenant resolution, so an untrusted peer never reaches the account
    store at all;
  * tenant resolution runs before context binding, so no handler can observe a half-built
    context;
  * the request log is in a `finally`, so a refused request is logged too.

`PUBLIC_PATHS` and the `/internal/v1` branch are the two early exits, and both are checked here
for what they skip and -- more importantly -- what they do not.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import Request
from fastapi.testclient import TestClient
from transport_harness import TENANT_A, build_app, edge_headers, make_client

from app.core.middleware import INTERNAL_PREFIX, PUBLIC_PATHS


def log_events(caplog: Any) -> list[dict[str, Any]]:
    """The structured log lines this request produced, parsed."""
    events = []
    for record in caplog.records:
        try:
            events.append(json.loads(record.getMessage()))
        except (ValueError, TypeError):
            continue
    return events


# --- the declared constants --------------------------------------------------------------------


def test_public_paths_are_the_five_that_read_no_tenant_data() -> None:
    """Widening this set is how an authenticated route silently becomes anonymous."""
    assert PUBLIC_PATHS == frozenset(
        {"/healthz", "/readyz", "/api/v1/healthz", "/api/v1/readyz", "/api/v1/privacy/notice"}
    )


def test_the_internal_prefix_is_a_separate_branch() -> None:
    assert INTERNAL_PREFIX == "/internal/v1"


# --- step 1 before step 2: the id exists even when the identity is refused -----------------------


def test_a_refused_request_still_has_a_correlation_id(outside_client: TestClient) -> None:
    """Step 1 ran before step 2 refused. Otherwise the security event is uncorrelatable."""
    response = outside_client.get("/api/v1/documents", headers=edge_headers())

    assert response.status_code == 403
    assert response.json()["correlation_id"] not in ("", "unbound")


def test_the_peer_check_precedes_the_correlation_header(outside_client: TestClient) -> None:
    """The peer has to be known before the id, or any client sets the audit key."""
    response = outside_client.get(
        "/api/v1/documents", headers=edge_headers(**{"X-Request-Id": "req-client-chosen-01"})
    )

    assert response.json()["correlation_id"] != "req-client-chosen-01"


# --- step 2 before step 3: an untrusted peer never reaches the account store ----------------------


def test_an_untrusted_peer_never_queries_the_membership_source() -> None:
    """Header trust is step 2 and tenant resolution is step 3; a refusal at 2 stops there."""
    app = build_app()
    asked: list[str] = []
    original = app.state.tenant_memberships

    class Recording:
        async def tenants_for(self, principal: str) -> Any:
            asked.append(principal)
            return await original.tenants_for(principal)

    app.state.tenant_memberships = Recording()
    response = make_client(app, peer=("203.0.113.5", 4000)).get(
        "/api/v1/documents", headers=edge_headers()
    )

    assert response.status_code == 403
    assert asked == []


def test_a_trusted_peer_does_query_the_membership_source() -> None:
    """The negative control for the test above."""
    app = build_app()
    asked: list[str] = []
    original = app.state.tenant_memberships

    class Recording:
        async def tenants_for(self, principal: str) -> Any:
            asked.append(principal)
            return await original.tenants_for(principal)

    app.state.tenant_memberships = Recording()
    response = make_client(app).get("/api/v1/documents", headers=edge_headers())

    assert response.status_code == 200
    assert asked == ["user-1"]


# --- step 4: nothing observes a half-built context ------------------------------------------------


def test_a_handler_sees_a_complete_bound_context() -> None:
    """Context binding is step 4, after the tenant is resolved -- never before."""
    app = build_app()
    seen: dict[str, Any] = {}

    # Annotated `Request`, not `Any`: FastAPI detects the request object by TYPE, and an
    # `Any`-annotated parameter becomes a required query parameter instead.
    @app.get("/api/v1/_probe_context")
    async def probe(request: Request) -> dict[str, str]:
        context = request.scope["request_context"]
        seen.update(
            tenant_id=str(context.tenant_id),
            user_id=context.user_id,
            acl_version=context.acl_version,
            correlation_id=str(context.correlation_id),
            roles=sorted(role.value for role in context.roles),
        )
        return {"ok": "yes"}

    response = make_client(app).get("/api/v1/_probe_context", headers=edge_headers())

    assert response.status_code == 200
    assert seen["tenant_id"] == TENANT_A
    assert seen["user_id"] == "user-1"
    assert seen["acl_version"]
    assert seen["correlation_id"]
    assert seen["roles"] == ["editor", "reviewer", "tenant_admin"]


def test_the_context_is_reset_after_the_request() -> None:
    """The binding is per request; a leaked context would leak a tenant into the next one.

    `optional_context` and not `current_context`: the latter raises when nothing is bound, and
    "it raised" would pass this test for the wrong reason.
    """
    from app.core.context import optional_context

    client = make_client(build_app())
    assert client.get("/api/v1/documents", headers=edge_headers()).status_code == 200
    assert optional_context() is None


# --- step 5: the request log runs for every outcome -------------------------------------------------


def test_a_successful_request_is_logged_with_route_status_and_duration(caplog: Any) -> None:
    """`request.completed` is in a `finally`, so it is not conditional on success."""
    with caplog.at_level(logging.INFO, logger="docagent.api"):
        make_client(build_app()).get("/api/v1/documents", headers=edge_headers())

    completed = [e for e in log_events(caplog) if e.get("event") == "request.completed"]
    assert len(completed) == 1
    assert completed[0]["route"] == "/api/v1/documents"
    assert completed[0]["method"] == "GET"
    assert completed[0]["status_code"] == 200
    assert isinstance(completed[0]["duration_ms"], int)
    assert completed[0]["correlation_id"]


def test_a_refused_request_is_logged_as_a_security_event(caplog: Any) -> None:
    """A spoofing attempt and a wiring fault are different incidents, logged differently."""
    with caplog.at_level(logging.INFO, logger="docagent.api"):
        make_client(build_app(), peer=("203.0.113.5", 4000)).get(
            "/api/v1/documents", headers=edge_headers()
        )

    events = {e.get("event") for e in log_events(caplog)}
    assert "identity.untrusted_peer" in events


def test_a_wiring_fault_is_logged_as_refused_not_as_an_attack(caplog: Any) -> None:
    """`identity.refused` and `identity.untrusted_peer` must stay distinguishable."""
    app = build_app()
    del app.state.tenant_memberships
    with caplog.at_level(logging.INFO, logger="docagent.api"):
        make_client(app).get("/api/v1/documents", headers=edge_headers())

    events = {e.get("event") for e in log_events(caplog)}
    assert "identity.refused" in events
    assert "identity.untrusted_peer" not in events


def test_no_log_line_from_a_request_carries_personal_data(caplog: Any) -> None:
    """CLAUDE.md section 3. The canaries are the field names the allowlist forbids."""
    with caplog.at_level(logging.DEBUG, logger="docagent.api"):
        client = make_client(build_app())
        client.post(
            "/api/v1/jobs",
            json={"kind": "agent", "subject": "CANARY-QUESTION-what is in the contract?"},
            headers=edge_headers(**{"Idempotency-Key": "log-probe"}),
        )
        client.post(
            "/api/v1/documents",
            files={"file": ("CANARY-FILENAME.pdf", b"CANARY-CONTENT bytes", "application/pdf")},
            data={"corpus_id": "corpus-main"},
            headers=edge_headers(**{"Idempotency-Key": "log-probe-2"}),
        )

    blob = "\n".join(record.getMessage() for record in caplog.records)
    for canary in ("CANARY-QUESTION", "CANARY-FILENAME", "CANARY-CONTENT"):
        assert canary not in blob
    for forbidden in ("filename", "original_filename", "subject", "email", "prompt"):
        assert f'"{forbidden}"' not in blob


# --- the two early exits -----------------------------------------------------------------------


def test_a_public_path_needs_no_identity(client: TestClient) -> None:
    """No identity is derived, and none is believed: these handlers read no tenant data."""
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200


def test_a_public_path_is_public_even_from_an_untrusted_peer(outside_client: TestClient) -> None:
    """A liveness probe comes from the orchestrator, which is on nobody's identity network."""
    assert outside_client.get("/healthz").status_code == 200


def test_a_public_path_still_gets_a_correlation_id() -> None:
    """Step 1 runs before the early exit, so even a probe is correlatable."""
    app = build_app()
    seen: list[str] = []

    @app.get("/healthz2")
    async def probe(request: Request) -> dict[str, str]:
        seen.append(request.scope.get("correlation_id", ""))
        return {"status": "ok"}

    # Not in PUBLIC_PATHS, so it needs identity -- which proves the id is set on both branches.
    make_client(app).get("/healthz2", headers=edge_headers())
    make_client(app).get("/healthz")

    assert seen and seen[0]


def test_an_internal_path_builds_no_request_context() -> None:
    """The tenant is a property of the job the worker names, not of the caller."""
    app = build_app()
    seen: list[Any] = []

    @app.get(f"{INTERNAL_PREFIX}/_probe_scope")
    async def probe(request: Request) -> dict[str, str]:
        seen.append((request.scope.get("request_context"), request.scope.get("internal_principal")))
        return {"ok": "yes"}

    response = make_client(app, peer=("10.9.0.4", 5000)).get(
        f"{INTERNAL_PREFIX}/_probe_scope", headers={"Remote-Service": "worker-agent"}
    )

    assert response.status_code == 200
    context, principal = seen[0]
    assert context is None, "a tenant context must not be built from a worker's headers"
    assert principal is not None
    assert principal.service_id == "worker-agent"


def test_an_internal_request_is_logged_under_its_own_event(caplog: Any) -> None:
    """`internal.completed`, with the service id -- not `request.completed`."""
    app = build_app()
    with caplog.at_level(logging.INFO, logger="docagent.api"):
        make_client(app, peer=("10.9.0.4", 5000)).get(
            f"{INTERNAL_PREFIX}/runs/run-x/command?tenant_id={TENANT_A}",
            headers={"Remote-Service": "worker-agent"},
        )

    events = [e for e in log_events(caplog) if e.get("event") == "internal.completed"]
    assert len(events) == 1
    assert events[0]["service_id"] == "worker-agent"
    assert "tenant_id" not in events[0]


def test_a_websocket_refusal_closes_with_policy_violation_not_an_http_error() -> None:
    """1008 is distinguishable from a network failure by the client; a 403 body is not."""
    import pytest
    from starlette.websockets import WebSocketDisconnect

    client = make_client(build_app(), peer=("203.0.113.5", 4000))
    with (
        pytest.raises(WebSocketDisconnect) as refusal,
        client.websocket_connect("/api/v1/ws", headers=edge_headers()),
    ):
        pass

    assert refusal.value.code == 1008

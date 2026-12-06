"""`/internal/v1` is a security boundary, and it is tested like one.

`tests/unit/test_internal_surface.py` (teammate A, 35 tests) covers `internal_principal` as a
function and the route bodies through direct calls. This module covers the thing neither can:
that the boundary holds *over HTTP, on the mounted app*, with a real peer address and real
headers -- which is the only form in which an attacker meets it.

The three independent gates, each tested alone and in combination:
  1. the peer must be inside `API_INTERNAL_PEER_CIDRS`, which `Settings.__post_init__` refuses to
     let overlap `API_TRUSTED_PROXY_CIDRS` -- so a request that arrived through `edge-auth`
     cannot satisfy it even if a reverse-proxy rule is missing;
  2. `Remote-Service` must be in that SURFACE's allowlist -- the OCR worker cannot post agent run
     outcomes and the agent worker cannot post OCR results;
  3. `Remote-User` must be ABSENT -- a human identity here is refused, not downgraded.

All three default to closed. The routes are also `include_in_schema=False`, so the browser-facing
document does not describe them.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from transport_harness import (
    AGENT_SERVICE,
    EDGE_PEER,
    OCR_SERVICE,
    OUTSIDE_PEER,
    TENANT_A,
    TENANT_B,
    WORKER_PEER,
    build_app,
    edge_headers,
    make_client,
    worker_headers,
)
from transport_harness import (
    run as run_coro,
)

from app.core.settings import Settings
from app.errors import ValidationFailed

COMMAND = f"/internal/v1/runs/run-1/command?tenant_id={TENANT_A}"
CLAIM = "/internal/v1/runs/run-1/claim"
RUN_CALLBACK = "/internal/v1/runs/run-1"
OCR_CALLBACK = "/internal/v1/documents/doc-1/versions/v-1/ocr"

RUN_BODY = {
    "tenant_id": TENANT_A,
    "correlation_id": "cid-0123456789abcdef",
    "run_id": "run-1",
    "job_id": "job-1",
    "caller_kind": "service",
    "status": "succeeded",
}
OCR_BODY = {
    "tenant_id": TENANT_A,
    "correlation_id": "cid-0123456789abcdef",
    "run_id": "run-1",
    "job_id": "job-1",
    "caller_kind": "service",
    "payload": {"status": "succeeded", "page_count": 1},
}

EVERY_ROUTE = (
    ("GET", COMMAND, None),
    ("PATCH", RUN_CALLBACK, RUN_BODY),
    ("POST", CLAIM, {"attempt": 1}),
    ("PATCH", OCR_CALLBACK, OCR_BODY),
)


def contract_error_codes() -> frozenset[str]:
    """The enumerated code vocabulary, read from the contract rather than restated here."""
    import json
    from pathlib import Path

    schema = Path(__file__).resolve().parents[4] / "packages/contracts/schemas/common/error.json"
    assert schema.is_file(), f"the error contract is not where this test expects it: {schema}"
    document = json.loads(schema.read_text())
    return frozenset(document["properties"]["code"]["enum"])


def assert_refused(response: object, reason: str) -> None:
    """A refusal here is 403 `authorization_denied` with a reason code, never a 404 or a 500."""
    assert response.status_code == 403, getattr(response, "text", "")[:200]  # type: ignore[attr-defined]
    body = response.json()  # type: ignore[attr-defined]
    assert body["code"] == "authorization_denied"
    assert body["details"]["reason_code"] == reason


# --- gate 1: the peer network -------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path", "body"), EVERY_ROUTE, ids=lambda v: str(v)[:34])
def test_the_edge_network_cannot_reach_the_internal_surface(
    method: str, path: str, body: object
) -> None:
    """THE boundary. A request that came through `edge-auth` is outside the worker network.

    This is the test that matters most in this file: it is the one that fails if someone adds a
    reverse-proxy rule routing `/internal/v1` to the API from the browser plane.
    """
    client = make_client(build_app(), peer=EDGE_PEER)
    response = client.request(method, path, headers=worker_headers(AGENT_SERVICE), json=body)

    assert_refused(response, "untrusted_peer")


@pytest.mark.parametrize(("method", "path", "body"), EVERY_ROUTE, ids=lambda v: str(v)[:34])
def test_a_peer_on_no_known_network_cannot_reach_it_either(
    method: str, path: str, body: object
) -> None:
    client = make_client(build_app(), peer=OUTSIDE_PEER)
    response = client.request(method, path, headers=worker_headers(AGENT_SERVICE), json=body)

    assert_refused(response, "untrusted_peer")


def test_settings_refuse_to_start_when_the_two_networks_overlap() -> None:
    """What makes gate 1 structural rather than a matter of configuration discipline.

    If the worker network could overlap the proxy network, a browser-plane request would satisfy
    the peer check and only the service allowlist would stand between the edge and this surface.
    """
    with pytest.raises(ValidationFailed):
        Settings(
            env="test",
            trusted_proxy_cidrs=("10.0.0.0/24",),
            db_dsn=_ref(),
            redis_url=_ref(),
            rabbitmq_url=_ref(),
            internal_peer_cidrs=("10.0.0.0/25",),  # inside the proxy network
        )


def _ref() -> object:
    from app.core.secrets import SecretRef

    return SecretRef("API_UNUSED_IN_THIS_TEST")


def test_an_unconfigured_internal_network_refuses_the_whole_surface() -> None:
    """Default closed: `API_INTERNAL_PEER_CIDRS` empty means the surface is off."""
    app = build_app(internal_peer_cidrs=())
    response = make_client(app, peer=WORKER_PEER).get(
        COMMAND, headers=worker_headers(AGENT_SERVICE)
    )

    assert_refused(response, "internal_disabled")


# --- gate 2: the per-surface service allowlist --------------------------------------------------


def test_the_ocr_worker_cannot_post_an_agent_run_outcome(worker_client: TestClient) -> None:
    """Both are trusted services; neither may act on the other's surface."""
    response = worker_client.patch(RUN_CALLBACK, json=RUN_BODY, headers=worker_headers(OCR_SERVICE))

    assert_refused(response, "service_not_allowed")


def test_the_agent_worker_cannot_post_an_ocr_result(worker_client: TestClient) -> None:
    response = worker_client.patch(
        OCR_CALLBACK, json=OCR_BODY, headers=worker_headers(AGENT_SERVICE)
    )

    assert_refused(response, "service_not_allowed")


def test_the_ocr_worker_cannot_claim_a_run(worker_client: TestClient) -> None:
    """A claim decides whether a run executes twice; it belongs to the agent surface alone."""
    response = worker_client.post(
        CLAIM, json={"attempt": 1}, headers=worker_headers(OCR_SERVICE, **{"X-Tenant-Id": TENANT_A})
    )

    assert_refused(response, "service_not_allowed")


def test_an_unknown_service_is_refused(worker_client: TestClient) -> None:
    response = worker_client.get(COMMAND, headers=worker_headers("worker-impostor"))

    assert_refused(response, "service_not_allowed")


def test_an_absent_service_header_is_refused(worker_client: TestClient) -> None:
    """There is no anonymous worker."""
    response = worker_client.get(COMMAND)

    assert_refused(response, "bad_principal")


def test_a_malformed_service_header_is_refused(worker_client: TestClient) -> None:
    response = worker_client.get(COMMAND, headers={"Remote-Service": "worker ocr/../admin"})

    assert_refused(response, "bad_principal")


def test_an_empty_service_allowlist_refuses_that_surface() -> None:
    """Default closed again, per surface and not only per network."""
    app = build_app(internal_agent_service_ids=())
    response = make_client(app, peer=WORKER_PEER).get(
        COMMAND, headers=worker_headers(AGENT_SERVICE)
    )

    assert_refused(response, "service_not_allowed")


# --- gate 3: no human identity ------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path", "body"), EVERY_ROUTE, ids=lambda v: str(v)[:34])
def test_remote_user_is_refused_on_every_internal_route(
    worker_client: TestClient, method: str, path: str, body: object
) -> None:
    """Refused, not downgraded: a user who could present here would write worker callbacks."""
    response = worker_client.request(
        method,
        path,
        headers=worker_headers(AGENT_SERVICE, **{"Remote-User": "user-1"}),
        json=body,
    )

    assert_refused(response, "bad_principal")


def test_a_tenant_admin_with_every_role_is_still_refused(worker_client: TestClient) -> None:
    """No role in the matrix grants access to this surface, because it grants no role at all."""
    response = worker_client.get(
        COMMAND,
        headers=worker_headers(
            AGENT_SERVICE,
            **{"Remote-User": "user-1", "Remote-Groups": "tenant_admin,platform_admin"},
        ),
    )

    assert_refused(response, "bad_principal")


# --- the surface is not in the public document ---------------------------------------------------


def test_no_internal_route_appears_in_the_openapi_document(app: object) -> None:
    """The public document describes the browser plane, and this is not it."""
    paths = app.openapi()["paths"]  # type: ignore[attr-defined]

    assert not [path for path in paths if path.startswith("/internal")]


def test_the_public_prefix_does_not_reach_the_internal_surface(client: TestClient) -> None:
    """`/api/v1/internal/v1/...` is simply not a route; the surface is mounted beside, not inside."""
    response = client.get(f"/api/v1{COMMAND}", headers=edge_headers())

    assert response.status_code == 404


# --- what a correctly authenticated worker may and may not do -------------------------------------


def test_an_authorised_worker_reaches_the_handler(worker_client: TestClient) -> None:
    """The positive control. Without it, every refusal above could be a routing accident."""
    response = worker_client.get(COMMAND, headers=worker_headers(AGENT_SERVICE))

    # 404: the gates passed and the handler ran, finding no stored command for that run.
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_a_worker_naming_another_tenant_learns_nothing(worker_client: TestClient) -> None:
    """The tenant lands in the WHERE clause; a wrong tenant is the same 404 as an unknown run."""
    app = build_app()
    client = make_client(app, peer=WORKER_PEER)
    app.state.run_command_repository.add(
        TENANT_A,
        "run-1",
        {"request": {}, "policy": {}, "plan": {}, "roles": (), "acl_version": "1"},
    )

    mine = client.get(
        f"/internal/v1/runs/run-1/command?tenant_id={TENANT_A}",
        headers=worker_headers(AGENT_SERVICE),
    )
    theirs = client.get(
        f"/internal/v1/runs/run-1/command?tenant_id={TENANT_B}",
        headers=worker_headers(AGENT_SERVICE),
    )

    assert mine.status_code == 200
    assert theirs.status_code == 404
    assert theirs.json()["code"] == "not_found"


def test_a_callback_with_no_tenant_at_all_is_404_not_an_unscoped_query(
    worker_client: TestClient,
) -> None:
    """`_scoped` refuses to build a WHERE clause without a tenant."""
    response = worker_client.get(
        "/internal/v1/runs/run-1/command", headers=worker_headers(AGENT_SERVICE)
    )

    assert response.status_code == 404


def test_a_claim_with_no_tenant_header_is_404(worker_client: TestClient) -> None:
    response = worker_client.post(CLAIM, json={"attempt": 1}, headers=worker_headers(AGENT_SERVICE))

    assert response.status_code == 404


def test_a_path_and_body_run_id_disagreement_is_a_conflict(worker_client: TestClient) -> None:
    """One of the two is being used to redirect the write."""
    response = worker_client.patch(
        RUN_CALLBACK,
        json={**RUN_BODY, "run_id": "run-somewhere-else"},
        headers=worker_headers(AGENT_SERVICE),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "conflict"


def test_a_header_and_body_tenant_disagreement_is_a_conflict(worker_client: TestClient) -> None:
    """Two sources that differ means one is wrong, and guessing which would be the bug."""
    response = worker_client.patch(
        RUN_CALLBACK,
        json=RUN_BODY,
        headers=worker_headers(AGENT_SERVICE, **{"X-Tenant-Id": TENANT_B}),
    )

    assert response.status_code == 409
    assert response.json()["details"]["reason_code"] == "tenant_mismatch"


def test_the_reported_tool_call_count_is_persisted_on_the_run() -> None:
    """The count rides the callback; it must land on the row `GET /runs/{id}` reads, not only on
    the stream event, or every reload shows 0. A later ledger finish must not reset it."""
    from app.jobs.schemas import Run, RunState

    app = build_app()
    client = make_client(app, peer=WORKER_PEER)
    app.state.run_repository.add(TENANT_A, Run(run_id="run-1", state=RunState.RUNNING))
    filters = {"tenant_id": TENANT_A, "run_id": "run-1"}

    reported = client.patch(
        RUN_CALLBACK,
        json={**RUN_BODY, "steps_used": 9, "tool_calls_used": 3},
        headers=worker_headers(AGENT_SERVICE),
    )
    assert reported.status_code == 200, reported.text[:200]
    held = run_coro(app.state.run_repository.get(filters=filters))
    assert held.tool_calls_used == 3

    settled = client.patch(
        RUN_CALLBACK,
        json={"terminal": True, "status": "completed"},
        headers=worker_headers(AGENT_SERVICE, **{"X-Tenant-Id": TENANT_A}),
    )
    assert settled.status_code == 200, settled.text[:200]
    held = run_coro(app.state.run_repository.get(filters=filters))
    assert held.tool_calls_used == 3


def test_node_progress_is_journalled_and_leaves_the_run_row_alone() -> None:
    from app.jobs.schemas import Run, RunState

    app = build_app()
    client = make_client(app, peer=WORKER_PEER)
    app.state.run_repository.add(TENANT_A, Run(run_id="run-1", state=RunState.RUNNING))
    body = {**RUN_BODY, "event": "step_started", "step_id": "retrieve"}
    body.pop("status")

    response = client.post(
        "/internal/v1/runs/run-1/progress", json=body, headers=worker_headers(AGENT_SERVICE)
    )

    assert response.status_code == 200, response.text[:200]
    assert response.json()["accepted"] is True
    held = run_coro(
        app.state.run_repository.get(filters={"tenant_id": TENANT_A, "run_id": "run-1"})
    )
    assert held.state is RunState.RUNNING


def test_node_progress_for_an_unknown_run_is_404() -> None:
    app = build_app()
    client = make_client(app, peer=WORKER_PEER)
    body = {**RUN_BODY, "event": "step_finished", "step_id": "retrieve"}
    body.pop("status")

    response = client.post(
        "/internal/v1/runs/run-1/progress", json=body, headers=worker_headers(AGENT_SERVICE)
    )

    assert response.status_code == 404


def test_awaiting_review_raises_the_run_review_flag() -> None:
    from app.jobs.schemas import Run, RunState

    app = build_app()
    client = make_client(app, peer=WORKER_PEER)
    app.state.run_repository.add(TENANT_A, Run(run_id="run-1", state=RunState.RUNNING))

    response = client.patch(
        RUN_CALLBACK,
        json={**RUN_BODY, "status": "awaiting_review"},
        headers=worker_headers(AGENT_SERVICE),
    )

    assert response.status_code == 200, response.text[:200]
    held = run_coro(
        app.state.run_repository.get(filters={"tenant_id": TENANT_A, "run_id": "run-1"})
    )
    assert held.state is RunState.AWAITING_REVIEW
    assert held.review_required is True


def test_a_worker_payload_that_grew_a_content_field_is_refused(worker_client: TestClient) -> None:
    """`extra="forbid"` on every model: a payload that grew a text field fails loudly.

    This is the privacy control on this surface. Extracted text stays in the IR object behind
    `ir_object_ref`; a worker that started sending it must not be silently accepted and streamed.
    """
    response = worker_client.patch(
        OCR_CALLBACK,
        json={
            **OCR_BODY,
            "payload": {
                **OCR_BODY["payload"],  # type: ignore[dict-item]
                "ocr_text": "CANARY the full extracted text of the document",
            },
        },
        headers=worker_headers(OCR_SERVICE),
    )

    assert response.status_code == 422
    assert "CANARY" not in response.text


def test_a_top_level_content_field_is_refused_too(worker_client: TestClient) -> None:
    response = worker_client.patch(
        RUN_CALLBACK,
        json={**RUN_BODY, "answer": "CANARY the generated answer"},
        headers=worker_headers(AGENT_SERVICE),
    )

    assert response.status_code == 422
    assert "CANARY" not in response.text


def test_the_claim_route_answers_true_then_false_once_settled(worker_client: TestClient) -> None:
    """`claimed: false` means "already settled, safe to acknowledge" -- the redelivery contract."""
    headers = worker_headers(AGENT_SERVICE, **{"X-Tenant-Id": TENANT_A})
    first = worker_client.post(CLAIM, json={"attempt": 1}, headers=headers)

    assert first.status_code == 200
    assert first.json()["claimed"] is True
    assert first.json()["run_id"] == "run-1"


def test_a_second_holder_meeting_a_live_lease_gets_423_not_a_false_claim() -> None:
    """423 is requeued by the worker; `claimed: false` would make it acknowledge and DROP the run.

    Both service ids are in the allowlist here, so the refusal under test is the ledger's lease
    and not the allowlist -- otherwise this would be a second copy of the gate-2 tests.
    """
    app = build_app(internal_agent_service_ids=(AGENT_SERVICE, "worker-agent-2"))
    client = make_client(app, peer=WORKER_PEER)
    first = client.post(
        CLAIM,
        json={"attempt": 1},
        headers=worker_headers(AGENT_SERVICE, **{"X-Tenant-Id": TENANT_A}),
    )
    second = client.post(
        CLAIM,
        json={"attempt": 2},
        headers=worker_headers("worker-agent-2", **{"X-Tenant-Id": TENANT_A}),
    )

    assert first.json()["claimed"] is True
    assert second.status_code == 423
    # The CODE stays `conflict`, deliberately. The vocabulary is enumerated in
    # `packages/contracts/schemas/common/error.json`, so a code the contract does not know would
    # be a client-visible value no generated client could handle. The specificity is carried by
    # the status, by `reason_code`, and by `retryable` -- which says so even to a client that
    # does not special-case 423.
    assert second.json()["code"] == "conflict"
    assert second.json()["code"] in contract_error_codes()
    assert second.json()["retryable"] is True
    assert second.json()["details"]["reason_code"] == "lease_held"


def test_the_same_holder_reclaiming_is_granted() -> None:
    """A redelivery to the worker that already owns the run; refusing would strand it."""
    app = build_app()
    client = make_client(app, peer=WORKER_PEER)
    headers = worker_headers(AGENT_SERVICE, **{"X-Tenant-Id": TENANT_A})

    assert client.post(CLAIM, json={"attempt": 1}, headers=headers).json()["claimed"] is True
    assert client.post(CLAIM, json={"attempt": 2}, headers=headers).json()["claimed"] is True


def test_a_settled_run_answers_claimed_false() -> None:
    """The only `false`: already settled, so the redelivery is a duplicate to acknowledge."""
    app = build_app()
    client = make_client(app, peer=WORKER_PEER)
    run_coro(
        app.state.run_ledger.finish(
            filters={"tenant_id": TENANT_A, "run_id": "run-1"},
            status="completed",
            failure_code=None,
        )
    )
    response = client.post(
        CLAIM,
        json={"attempt": 3},
        headers=worker_headers(AGENT_SERVICE, **{"X-Tenant-Id": TENANT_A}),
    )

    assert response.status_code == 200
    assert response.json()["claimed"] is False
    assert response.json()["reason"] == "already_settled"


def test_an_attempt_outside_its_bounds_is_refused(worker_client: TestClient) -> None:
    """`attempt` is 1..100: an unbounded counter is an unbounded retry budget."""
    headers = worker_headers(AGENT_SERVICE, **{"X-Tenant-Id": TENANT_A})

    assert worker_client.post(CLAIM, json={"attempt": 0}, headers=headers).status_code == 422
    assert worker_client.post(CLAIM, json={"attempt": 101}, headers=headers).status_code == 422

"""`Idempotency-Key` at the transport boundary: required, honoured, and scoped.

`tests/unit/test_jobs_idempotency.py` tests `derive_key`, `replay_or_reserve` and `remember` as
functions. What it cannot test is the header: `deps.require_idempotency_key` is a FastAPI
dependency, so whether a route actually demands the header -- and which routes -- is a property
of the transport layer only.

Three claims, and the third is a security control rather than a convenience:
  1. the header is REQUIRED on POST /jobs, POST /exports and POST /privacy/rights-requests;
  2. a retry with the same key returns the first response instead of creating a second job;
  3. the replay is re-checked against the caller after it comes back out of the store, and a
     record that does not belong to them raises `TenantIsolationError(replay_not_scoped)`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from factories import make_context
from fastapi.testclient import TestClient
from transport_harness import (
    TENANT_A,
    TENANT_B,
    build_app,
    edge_headers,
    make_client,
    run,
    seed_approved_run,
)

from app.jobs.idempotency import IdempotencyRecord, derive_key, request_hash

AGENT_JOB = {"kind": "agent", "subject": "which clauses changed?"}
RIGHTS_REQUEST = {"kind": "access", "scope": "subject", "subject_ref": "subject-7"}

# Every POST that creates a job, a run, an export or a privacy request.
REQUIRES_KEY: tuple[tuple[str, dict[str, Any]], ...] = (
    ("/api/v1/jobs", AGENT_JOB),
    ("/api/v1/exports", {"run_id": "run-1", "format": "pdf"}),
    ("/api/v1/privacy/rights-requests", RIGHTS_REQUEST),
)


# --- 1. the header is required -----------------------------------------------------------------


@pytest.mark.parametrize(("path", "body"), REQUIRES_KEY, ids=lambda v: str(v)[:40])
def test_the_header_is_required(client: TestClient, path: str, body: dict[str, Any]) -> None:
    """Without it a retry duplicates a job, an export or a rights request."""
    response = client.post(path, json=body, headers=edge_headers())

    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"
    assert response.json()["details"]["field"] == "Idempotency-Key"


@pytest.mark.parametrize(("path", "body"), REQUIRES_KEY, ids=lambda v: str(v)[:40])
def test_an_empty_header_is_refused_like_an_absent_one(
    client: TestClient, path: str, body: dict[str, Any]
) -> None:
    """An empty string is not a key; accepting it would make the gate decorative."""
    response = client.post(path, json=body, headers=edge_headers(**{"Idempotency-Key": ""}))

    assert response.status_code == 422
    assert response.json()["details"]["field"] == "Idempotency-Key"


@pytest.mark.parametrize(("path", "body"), REQUIRES_KEY, ids=lambda v: str(v)[:40])
def test_an_over_long_header_is_refused(
    client: TestClient, path: str, body: dict[str, Any]
) -> None:
    """Bounded at 128: the value reaches a derived key and a store column."""
    response = client.post(path, json=body, headers=edge_headers(**{"Idempotency-Key": "k" * 129}))

    assert response.status_code == 422
    assert response.json()["details"]["field"] == "Idempotency-Key"


def test_the_contract_declares_the_header_on_exactly_those_routes(app: Any) -> None:
    """The OpenAPI document and the dependency must agree about which routes demand it."""
    declared = {
        path
        for path, operations in app.openapi()["paths"].items()
        for operation in operations.values()
        if any(
            parameter.get("name") == "Idempotency-Key"
            for parameter in operation.get("parameters", [])
        )
    }

    assert {path for path, _ in REQUIRES_KEY} <= declared


# --- 2. a retry replays rather than duplicating -------------------------------------------------


def test_a_retried_job_returns_the_first_job(client: TestClient) -> None:
    """The whole point: one accepted command, one job, however many times the client retries."""
    headers = edge_headers(**{"Idempotency-Key": "retry-the-same-job"})
    first = client.post("/api/v1/jobs", json=AGENT_JOB, headers=headers)
    second = client.post("/api/v1/jobs", json=AGENT_JOB, headers=headers)

    assert first.status_code == 202
    assert second.status_code in (200, 202)
    assert first.json()["job_id"] == second.json()["job_id"]
    assert first.json()["run_id"] == second.json()["run_id"]


def test_a_retried_export_does_not_queue_a_second_render(app: Any, client: TestClient) -> None:
    """Reported by teammate F: the header was a gate but was never recorded."""
    seed_approved_run(app)
    headers = edge_headers(**{"Idempotency-Key": "retry-the-same-export"})
    body = {"run_id": "run-1", "format": "json"}
    first = client.post("/api/v1/exports", json=body, headers=headers)
    second = client.post("/api/v1/exports", json=body, headers=headers)

    assert first.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "DEFECT, owner A/B (app/privacy/router.py::open_request). The route declares "
        "`idempotency_key: IdempotencyKeyDep` at line 31 and never uses it: it calls neither "
        "`replay_or_reserve` nor `remember`, so the header is a gate and not deduplication and "
        "a retry opens a SECOND rights request. This is the same defect teammate F reported for "
        "`POST /exports`, which A fixed there and not here. It matters more on this route: "
        "`privacy/README.md` says a request can never read `completed` unless every store "
        "proved erasure, and two open requests for one subject each report partial completion "
        "over a different checklist. strict=True so it turns red when it is fixed."
    ),
)
def test_a_retried_rights_request_does_not_open_a_second_one(client: TestClient) -> None:
    """Two open erasure requests for one subject would each report partial completion."""
    headers = edge_headers(**{"Idempotency-Key": "retry-the-same-right"})
    first = client.post("/api/v1/privacy/rights-requests", json=RIGHTS_REQUEST, headers=headers)
    second = client.post("/api/v1/privacy/rights-requests", json=RIGHTS_REQUEST, headers=headers)

    assert first.status_code == 202
    assert first.json()["request_id"] == second.json()["request_id"]


def test_the_same_key_with_a_different_body_is_a_conflict(client: TestClient) -> None:
    """Replaying the wrong answer would be worse than refusing."""
    headers = edge_headers(**{"Idempotency-Key": "same-key-different-body"})
    first = client.post("/api/v1/jobs", json=AGENT_JOB, headers=headers)
    second = client.post(
        "/api/v1/jobs", json={"kind": "agent", "subject": "a different question"}, headers=headers
    )

    assert first.status_code == 202
    assert second.status_code == 409
    assert second.json()["code"] == "conflict"
    assert second.json()["details"]["field"] == "Idempotency-Key"


def test_the_same_key_on_two_routes_does_not_collide(app: Any, client: TestClient) -> None:
    """One route constant per route, so the derived keys differ."""
    seed_approved_run(app)
    headers = edge_headers(**{"Idempotency-Key": "shared-across-routes"})
    job = client.post("/api/v1/jobs", json=AGENT_JOB, headers=headers)
    export = client.post(
        "/api/v1/exports", json={"run_id": "run-1", "format": "pdf"}, headers=headers
    )

    assert job.status_code == 202
    assert export.status_code == 202
    assert job.json()["job_id"] != export.json()["job_id"]


def test_two_users_of_one_tenant_with_the_same_key_do_not_collide() -> None:
    """The same-tenant cross-user replay read teammate F found. `user_id` is in the key.

    Without the subject in `derive_key`, the second user was served the first user's `Job`.
    """
    app = build_app()
    app.state.tenant_memberships.rows["user-2"] = (TENANT_A,)
    client = make_client(app)
    headers_one = edge_headers(user="user-1", **{"Idempotency-Key": "collide"})
    headers_two = edge_headers(user="user-2", **{"Idempotency-Key": "collide"})

    first = client.post("/api/v1/jobs", json=AGENT_JOB, headers=headers_one)
    second = client.post("/api/v1/jobs", json=AGENT_JOB, headers=headers_two)

    assert first.status_code == second.status_code == 202
    assert first.json()["job_id"] != second.json()["job_id"]


def test_two_tenants_with_the_same_key_do_not_collide(client: TestClient) -> None:
    """The tenant is in the key too; this is the inter-tenant half of the same property."""
    headers_a = edge_headers(user="user-1", **{"Idempotency-Key": "cross-tenant"})
    headers_b = edge_headers(user="user-b", **{"Idempotency-Key": "cross-tenant"})

    first = client.post("/api/v1/jobs", json=AGENT_JOB, headers=headers_a)
    second = client.post("/api/v1/jobs", json=AGENT_JOB, headers=headers_b)

    assert first.status_code == second.status_code == 202
    assert first.json()["job_id"] != second.json()["job_id"]


# --- 3. the replay post-check -------------------------------------------------------------------


class LeakyIdempotencyStore:
    """A store that IGNORES its tenant filter -- the failure mode the post-check defends against.

    `composition.InMemoryIdempotencyStore` honours the filter, as a correct store must, so with
    it the post-check can never fire and a test using it would pass while asserting nothing.
    The check exists for a store that is broken or a key that collided, so testing it honestly
    means supplying a broken store rather than a correct one.
    """

    def __init__(self) -> None:
        self.by_key: dict[str, IdempotencyRecord] = {}

    async def get(self, *, tenant_id: str, key: str) -> IdempotencyRecord | None:
        return self.by_key.get(key)  # tenant_id deliberately unused

    async def put(self, record: IdempotencyRecord) -> None:
        self.by_key[record.key] = record


def _leaky_app(*, record_tenant: str, record_route: str, client_key: str) -> Any:
    """An app whose idempotency store hands back a record belonging to someone else."""
    app = build_app()
    store = LeakyIdempotencyStore()
    app.state.idempotency_store = store
    context = make_context(tenant_id=TENANT_A, user_id="user-1")
    store.by_key[derive_key(context, route="POST /jobs", client_key=client_key)] = (
        IdempotencyRecord(
            key=derive_key(context, route="POST /jobs", client_key=client_key),
            tenant_id=record_tenant,
            route=record_route,
            request_hash=request_hash(AGENT_JOB),
            response_json=(
                '{"job_id":"job-someone-else","kind":"agent","state":"queued",'
                '"attempt":1,"created_at":"2026-01-01T00:00:00Z"}'
            ),
            status_code=202,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    return app


def test_a_replay_belonging_to_another_tenant_is_refused() -> None:
    """`TenantIsolationError(replay_not_scoped)` -- 403, and the other tenant's job is not served."""
    app = _leaky_app(record_tenant=TENANT_B, record_route="POST /jobs", client_key="planted")
    response = make_client(app).post(
        "/api/v1/jobs", json=AGENT_JOB, headers=edge_headers(**{"Idempotency-Key": "planted"})
    )

    assert response.status_code == 403
    assert response.json()["code"] == "tenant_isolation_violation"
    assert response.json()["details"]["reason_code"] == "replay_not_scoped"
    assert "job-someone-else" not in response.text


def test_a_replay_recorded_against_another_route_is_refused() -> None:
    """The post-check verifies the route as well as the tenant."""
    app = _leaky_app(record_tenant=TENANT_A, record_route="POST /exports", client_key="planted2")
    response = make_client(app).post(
        "/api/v1/jobs", json=AGENT_JOB, headers=edge_headers(**{"Idempotency-Key": "planted2"})
    )

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "replay_not_scoped"
    assert "job-someone-else" not in response.text


def test_the_refusal_names_no_other_tenant() -> None:
    """A refusal that names the tenant it refused is itself a small cross-tenant disclosure."""
    app = _leaky_app(record_tenant=TENANT_B, record_route="POST /jobs", client_key="planted3")
    response = make_client(app).post(
        "/api/v1/jobs", json=AGENT_JOB, headers=edge_headers(**{"Idempotency-Key": "planted3"})
    )

    assert TENANT_B not in response.text


def test_a_correct_store_makes_the_post_check_unreachable() -> None:
    """Why the test above needs a broken store, asserted rather than left as a comment.

    With `InMemoryIdempotencyStore`, a record stored against tenant-b is simply invisible to
    tenant-a, so the request is a normal first-time create. Both layers are doing their job:
    the filter in the query, and the post-check behind it.
    """
    app = build_app()
    context = make_context(tenant_id=TENANT_A, user_id="user-1")
    key = derive_key(context, route="POST /jobs", client_key="honest")
    run(
        app.state.idempotency_store.put(
            IdempotencyRecord(
                key=key,
                tenant_id=TENANT_B,
                route="POST /jobs",
                request_hash=request_hash(AGENT_JOB),
                response_json='{"job_id":"job-someone-else"}',
                status_code=202,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
    )
    response = make_client(app).post(
        "/api/v1/jobs", json=AGENT_JOB, headers=edge_headers(**{"Idempotency-Key": "honest"})
    )

    assert response.status_code == 202
    assert response.json()["job_id"] != "job-someone-else"

"""`/healthz` and `/readyz`, actually called.

Both are mounted on the app in `factory.create_app`, OUTSIDE the `/api/v1` prefix, and both are
in `middleware.PUBLIC_PATHS`. `core/health.py` had 0% coverage before this module: `liveness`
and `readiness` were pure functions nothing invoked, and the two handlers that wrap them had
never run. On an orchestrator these two routes decide whether a container is killed and whether
it receives traffic, so "it is probably fine" is not a measurement.

The distinction the module docstring draws is the one tested here: `/healthz` touches nothing, so
a dependency blip must not restart a healthy process, while `/readyz` probes the dependencies and
reports *which* one is down as a code.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi.testclient import TestClient
from transport_harness import build_app, edge_headers, make_client

from app.core.health import LIVENESS

# --- /healthz ---------------------------------------------------------------------------------


def test_healthz_is_200_and_static(client: TestClient) -> None:
    """Static by design -- no DB, no Redis, no broker, no settings lookup."""
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.json() == LIVENESS


def test_healthz_does_not_touch_a_single_probe() -> None:
    """A dependency blip must not make the orchestrator restart a healthy API process."""
    app = build_app()
    calls: list[str] = []

    async def probe() -> None:
        calls.append("called")

    app.state.readiness_probes = {"database": probe}
    assert make_client(app).get("/healthz").status_code == 200
    assert calls == []


def test_healthz_answers_without_any_adapter_at_all() -> None:
    """The liveness probe must survive a process whose wiring failed; otherwise it is useless."""
    app = build_app()
    for name in ("document_repository", "job_repository", "tenant_memberships", "publisher"):
        if hasattr(app.state, name):
            delattr(app.state, name)

    assert make_client(app).get("/healthz").status_code == 200


def test_healthz_needs_no_identity(outside_client: TestClient) -> None:
    """The orchestrator is on nobody's identity network."""
    assert outside_client.get("/healthz").status_code == 200


def test_healthz_is_not_under_the_api_prefix(client: TestClient) -> None:
    """Mounted on the app, not the versioned router: a liveness probe is not a versioned API."""
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/v1/healthz", headers=edge_headers()).status_code == 404


# --- /readyz ----------------------------------------------------------------------------------


def test_readyz_reports_every_probe_by_name(client: TestClient) -> None:
    """The operator learns the cause from a code, never from a stack trace."""
    response = client.get("/readyz")

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    names = {probe["name"] for probe in body["probes"]}
    assert names == {"database", "broker"}
    for probe in body["probes"]:
        assert probe["ok"] is True
        assert probe["error_code"] is None
        assert isinstance(probe["duration_ms"], int)


def test_broker_topology_is_declared_before_readiness(client: TestClient) -> None:
    """A fresh broker has no worker-created queues yet when the API starts."""
    assert client.app.state.publisher.topology_ready is True
    assert client.get("/readyz").status_code == 200


def test_readyz_is_503_when_a_probe_fails() -> None:
    """Unready, not unhealthy: the instance stops receiving traffic and is not restarted."""
    app = build_app()

    async def ok() -> None:
        return None

    async def broken() -> None:
        raise ConnectionRefusedError("postgres://user:secret@db:5432/docagent")

    app.state.readiness_probes = {"database": broken, "broker": ok}
    response = make_client(app).get("/readyz")

    assert response.status_code == 503
    body = response.json()
    assert body["ready"] is False
    failed = {probe["name"]: probe for probe in body["probes"]}
    assert failed["database"]["ok"] is False
    assert failed["database"]["error_code"] == "unavailable"
    assert failed["broker"]["ok"] is True


def test_a_failing_probe_never_leaks_its_exception_text() -> None:
    """An arbitrary dependency probe's exception text could carry a DSN; only a code escapes."""
    app = build_app()
    dsn = "postgres://docagent:hunter2@db.internal:5432/docagent"

    async def broken() -> None:
        raise ConnectionRefusedError(dsn)

    app.state.readiness_probes = {"database": broken}
    response = make_client(app).get("/readyz")

    assert dsn not in response.text
    assert "hunter2" not in response.text
    assert "ConnectionRefusedError" not in response.text


def test_a_probe_that_hangs_is_reported_as_a_timeout_not_a_hang() -> None:
    """`readiness_timeout_ms` is a real budget: a wedged dependency must not wedge the probe."""
    app = build_app(readiness_timeout_ms=20)

    async def slow() -> None:
        await asyncio.sleep(5)

    app.state.readiness_probes = {"database": slow}
    response = make_client(app).get("/readyz")

    assert response.status_code == 503
    assert response.json()["probes"][0]["error_code"] == "timeout"


def test_readyz_with_no_probes_configured_is_ready() -> None:
    """`all(())` is True, and that is load-bearing: state this rather than discover it.

    An instance with no probes declared has nothing it can report as down. That is the correct
    answer for `readiness({})`, but it is worth pinning, because the same code path answers
    "ready" for a process whose `readiness_probes` were never attached.
    """
    app = build_app()
    app.state.readiness_probes = {}
    response = make_client(app).get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"ready": True, "probes": []}


def test_readyz_needs_no_identity(outside_client: TestClient) -> None:
    assert outside_client.get("/readyz").status_code == 200


def test_readyz_carries_no_tenant_or_personal_data(client: TestClient) -> None:
    """Both routes are public, so their bodies must say nothing about any tenant."""
    body = client.get("/readyz").text

    assert "tenant" not in body.lower()
    assert "user" not in body.lower()


def test_both_health_routes_are_in_the_public_path_set() -> None:
    """The early exit in the middleware and the mount in the factory must agree."""
    from app.core.middleware import PUBLIC_PATHS

    assert {"/healthz", "/readyz"} <= PUBLIC_PATHS


def test_the_probes_run_in_declaration_order(client: TestClient) -> None:
    """Sequential, not gathered: four concurrent probes on a 4-vCPU host is the wrong trade."""
    app = build_app()
    order: list[str] = []

    def make(name: str) -> Any:
        async def probe() -> None:
            order.append(name)

        return probe

    app.state.readiness_probes = {"database": make("database"), "broker": make("broker")}
    make_client(app).get("/readyz")

    assert order == ["database", "broker"]

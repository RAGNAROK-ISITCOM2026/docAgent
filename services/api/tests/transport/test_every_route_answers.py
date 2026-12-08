"""Every mounted route is reached over HTTP and answers something other than a 500.

This is the test the package did not have. All 761 pre-existing tests call domain functions with
a hand-built `RequestContext`, so a route whose adapter was never attached to `app.state` raised
`InternalError(missing_adapter)` at request time and no test noticed. Six routes were in exactly
that state before this wave.

What "answers" means here is deliberately weak: a 404, a 409 or a 422 all count. The claim is
only that the transport seam resolves — routing, dependency injection, identity, the response
model and the exception handlers all executed — not that the business rule is right. The business
rules have their own suites, and duplicating them here would create a second, weaker copy.

What it refuses is specific:
  * no 500 of any kind, and
  * no error envelope carrying `missing_adapter`, at any status.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, NamedTuple

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from transport_harness import (
    AGENT_SERVICE,
    OCR_SERVICE,
    TENANT_A,
    build_app,
    edge_headers,
    make_client,
    worker_headers,
)

from app.internal_v1 import router as internal_router
from app.jobs.routing import JobKind
from app.jobs.schemas import JobRequest

IDEMPOTENT = {"Idempotency-Key": "transport-suite-key-1"}


class Call(NamedTuple):
    """One concrete request, plus the route template it must match in the route table."""

    method: str
    template: str
    url: str
    options: dict[str, Any]

    def __str__(self) -> str:
        return f"{self.method} {self.template}"


# Ids that do not exist are used on purpose: a 404 proves the handler ran, and it keeps this
# table independent of whatever any seeding helper does.
PUBLIC_CALLS: tuple[Call, ...] = (
    Call("GET", "/api/v1/documents", "/api/v1/documents", {}),
    Call(
        "POST",
        "/api/v1/documents",
        "/api/v1/documents",
        {
            "files": {"file": ("u.bin", b"%PDF-1.7 fixture bytes", "application/pdf")},
            "data": {"corpus_id": "corpus-main"},
            "headers": IDEMPOTENT,
        },
    ),
    Call("GET", "/api/v1/documents/{document_id}", "/api/v1/documents/doc-missing", {}),
    Call(
        "GET",
        "/api/v1/documents/{document_id}/versions",
        "/api/v1/documents/doc-missing/versions",
        {},
    ),
    # The reader's text route. A missing document answers 404 here exactly as the others do --
    # `read_document` is the gate and it runs before any object is fetched.
    Call(
        "GET",
        "/api/v1/documents/{document_id}/analysis",
        "/api/v1/documents/doc-missing/analysis",
        {},
    ),
    Call(
        "GET",
        "/api/v1/documents/{document_id}/versions/{version_id}/text",
        "/api/v1/documents/doc-missing/versions/v-missing/text",
        {},
    ),
    # The original PDF for the in-app viewer: the same `read_document` gate answers 404 first.
    Call(
        "GET",
        "/api/v1/documents/{document_id}/versions/{version_id}/original",
        "/api/v1/documents/doc-missing/versions/v-missing/original",
        {},
    ),
    Call("GET", "/api/v1/jobs", "/api/v1/jobs", {}),
    Call(
        "POST",
        "/api/v1/jobs",
        "/api/v1/jobs",
        # `agent` and not `ocr`: see `test_posting_a_documented_job_kind_must_not_500` below,
        # which records that three of the four documented kinds currently do.
        {"json": {"kind": "agent", "subject": "what obligations apply?"}, "headers": IDEMPOTENT},
    ),
    Call("GET", "/api/v1/jobs/{job_id}", "/api/v1/jobs/job-missing", {}),
    # The assistant (ADR 0023). A missing document answers 404 before anything is stored; an
    # unknown message answers 404 exactly like another user's.
    Call(
        "POST",
        "/api/v1/assistant/messages",
        "/api/v1/assistant/messages",
        {"json": {"message": "hello", "document_id": "doc-missing"}, "headers": IDEMPOTENT},
    ),
    Call(
        "GET",
        "/api/v1/assistant/messages/{message_id}",
        "/api/v1/assistant/messages/am-missing",
        {},
    ),
    Call(
        "POST",
        "/api/v1/exports",
        "/api/v1/exports",
        {"json": {"run_id": "run-missing", "format": "pdf"}, "headers": IDEMPOTENT},
    ),
    Call("GET", "/api/v1/runs/{run_id}", "/api/v1/runs/run-missing", {}),
    Call(
        "POST",
        "/api/v1/runs/{run_id}/review",
        "/api/v1/runs/run-missing/review",
        {"json": {"decision": "approve", "reason_key": "review.ok"}},
    ),
    Call("GET", "/api/v1/runs/{run_id}/events", "/api/v1/runs/run-missing/events", {}),
    Call("GET", "/api/v1/reports/{run_id}", "/api/v1/reports/run-missing", {}),
    # The run-scoped reads the Audit Center and the Analysis Center are built on. Unknown run on
    # purpose, as everywhere above: a 404 from `_run_access` proves the handler ran and that the
    # ACL join was consulted *before* the store, which is the ordering these routes exist to keep.
    Call("GET", "/api/v1/runs/{run_id}/findings", "/api/v1/runs/run-missing/findings", {}),
    Call("GET", "/api/v1/runs/{run_id}/analysis", "/api/v1/runs/run-missing/analysis", {}),
    Call(
        "GET",
        "/api/v1/documents/{document_id}/runs",
        "/api/v1/documents/doc-missing/runs",
        {},
    ),
    # The report patch surface. Both writes carry `Idempotency-Key`, because a retried accept
    # that appended a second version would double-record one human decision.
    Call(
        "POST",
        "/api/v1/reports/{run_id}/patch",
        "/api/v1/reports/run-missing/patch",
        {
            "json": {
                "base_version": 1,
                "reason_key": "review.section.accepted",
                "decisions": [
                    {
                        "section_id": "sec-1",
                        "decision": "accepted",
                        "reason_key": "review.section.accepted",
                    }
                ],
            },
            "headers": IDEMPOTENT,
        },
    ),
    Call(
        "POST",
        "/api/v1/reports/{run_id}/restore",
        "/api/v1/reports/run-missing/restore",
        {
            "json": {"target_version": 1, "reason_key": "review.version.restored"},
            "headers": IDEMPOTENT,
        },
    ),
    Call(
        "GET",
        "/api/v1/reports/{run_id}/versions",
        "/api/v1/reports/run-missing/versions",
        {},
    ),
    Call(
        "GET",
        "/api/v1/reports/{run_id}/versions/{version}",
        "/api/v1/reports/run-missing/versions/1",
        {},
    ),
    Call("GET", "/api/v1/privacy/rights-requests", "/api/v1/privacy/rights-requests", {}),
    Call(
        "POST",
        "/api/v1/privacy/rights-requests",
        "/api/v1/privacy/rights-requests",
        {
            "json": {"kind": "erasure", "scope": "document", "document_id": "doc-1"},
            "headers": IDEMPOTENT,
        },
    ),
    Call(
        "GET",
        "/api/v1/privacy/rights-requests/{request_id}",
        "/api/v1/privacy/rights-requests/req-missing",
        {},
    ),
    Call(
        "GET",
        "/api/v1/privacy/legal-basis/{document_type}/{basis_ref}",
        "/api/v1/privacy/legal-basis/invoice/lb-missing",
        {},
    ),
    Call(
        "PUT",
        "/api/v1/privacy/legal-basis/{document_type}/{basis_ref}",
        "/api/v1/privacy/legal-basis/invoice/lb-transport",
        {"json": {"basis": "contract", "purposes": ["analysis"]}},
    ),
    Call(
        "DELETE",
        "/api/v1/privacy/legal-basis/{document_type}/{basis_ref}",
        "/api/v1/privacy/legal-basis/invoice/lb-missing",
        {},
    ),
    Call("GET", "/api/v1/admin/models", "/api/v1/admin/models", {}),
    # The two reads that make an activation legible. Without them the Admin page renders
    # "activation state not readable" and `/ai-disclosure` cannot name the active provider
    # (handoff W6-3). The list answers 200 with `[]` for a tenant that has activated nothing,
    # which is a fact; the single read answers 404, which is a different one.
    Call("GET", "/api/v1/admin/providers", "/api/v1/admin/providers", {}),
    Call(
        "GET",
        "/api/v1/admin/providers/{provider_id}",
        "/api/v1/admin/providers/provider-missing",
        {},
    ),
    Call(
        "PUT",
        "/api/v1/admin/providers/{provider_id}",
        "/api/v1/admin/providers/provider-x",
        {
            "json": {
                "provider_id": "provider-x",
                "tenant_id": TENANT_A,
                "mode": "tenant_key",
                "region": "eu-west-1",
                "retention_days": 0,
                "dpa_on_file": True,
            }
        },
    ),
    Call(
        "DELETE",
        "/api/v1/admin/providers/{provider_id}",
        "/api/v1/admin/providers/provider-x",
        {},
    ),
    # The export download surface. Unknown ids on purpose, as above: a 404 proves the handler
    # ran, and `GET /exports/{id}` re-checks the ACL against the artefact's recorded sources
    # before it opens a byte, so an absent artefact must not reach the stream at all.
    Call("GET", "/api/v1/exports/{export_id}", "/api/v1/exports/export-missing", {}),
    Call(
        "GET",
        "/api/v1/exports/{export_id}/manifest",
        "/api/v1/exports/export-missing/manifest",
        {},
    ),
    # The corpus -> document-type configuration a tenant_admin needs before any upload can be
    # accepted: with no mapping, `resolve_document_type` blocks the corpus.
    Call("GET", "/api/v1/admin/corpora", "/api/v1/admin/corpora", {}),
    Call(
        "PUT",
        "/api/v1/admin/corpora/{corpus_id}",
        "/api/v1/admin/corpora/corpus-main",
        {"json": {"document_type": "invoice"}},
    ),
    Call(
        "DELETE",
        "/api/v1/admin/corpora/{corpus_id}",
        "/api/v1/admin/corpora/corpus-missing",
        {},
    ),
)


class InternalCall(NamedTuple):
    method: str
    template: str
    url: str
    service: str
    options: dict[str, Any]

    def __str__(self) -> str:
        return f"{self.method} {self.template}"


_WORKER_ENVELOPE = {
    "tenant_id": TENANT_A,
    "correlation_id": "cid-0123456789abcdef",
    "job_id": "job-1",
    "caller_kind": "service",
}

INTERNAL_CALLS: tuple[InternalCall, ...] = (
    InternalCall(
        "GET",
        "/internal/v1/runs/{run_id}/command",
        f"/internal/v1/runs/run-missing/command?tenant_id={TENANT_A}",
        AGENT_SERVICE,
        {},
    ),
    InternalCall(
        "PATCH",
        "/internal/v1/runs/{run_id}",
        "/internal/v1/runs/run-missing",
        AGENT_SERVICE,
        {"json": {**_WORKER_ENVELOPE, "run_id": "run-missing", "status": "succeeded"}},
    ),
    InternalCall(
        "POST",
        "/internal/v1/runs/{run_id}/claim",
        "/internal/v1/runs/run-missing/claim",
        AGENT_SERVICE,
        {"json": {"attempt": 1}, "headers": {"X-Tenant-Id": TENANT_A}},
    ),
    InternalCall(
        "POST",
        "/internal/v1/runs/{run_id}/progress",
        "/internal/v1/runs/run-missing/progress",
        AGENT_SERVICE,
        {
            "json": {
                **_WORKER_ENVELOPE,
                "run_id": "run-missing",
                "event": "step_started",
                "step_id": "retrieve",
            }
        },
    ),
    InternalCall(
        "PATCH",
        "/internal/v1/documents/{document_id}/versions/{version_id}/ocr",
        "/internal/v1/documents/doc-missing/versions/v-1/ocr",
        OCR_SERVICE,
        {
            "json": {
                **_WORKER_ENVELOPE,
                "run_id": "run-1",
                "payload": {"status": "succeeded", "page_count": 1},
            }
        },
    ),
)


def assert_answered(response: Any, where: str) -> None:
    """The one assertion this module makes, stated once."""
    assert response.status_code != 500, f"{where} returned 500: {response.text[:300]}"
    if response.headers.get("content-type", "").startswith("application/json"):
        body = response.json()
        if isinstance(body, dict):
            details = body.get("details") or {}
            assert details.get("reason_code") != "missing_adapter", (
                f"{where} answered {response.status_code} with an unwired adapter: "
                f"{details.get('field')}"
            )


@pytest.mark.parametrize("call", PUBLIC_CALLS, ids=str)
def test_a_public_route_answers_without_an_unwired_adapter(client: TestClient, call: Call) -> None:
    """Every public operation resolves through the transport seam to a real handler."""
    options = dict(call.options)
    headers = edge_headers(**options.pop("headers", {}))
    response = client.request(call.method, call.url, headers=headers, **options)
    assert_answered(response, str(call))


@pytest.mark.parametrize("call", INTERNAL_CALLS, ids=str)
def test_an_internal_route_answers_without_an_unwired_adapter(
    worker_client: TestClient, call: InternalCall
) -> None:
    """The worker surface resolves too, from a peer on the worker network."""
    options = dict(call.options)
    headers = worker_headers(call.service, **options.pop("headers", {}))
    response = worker_client.request(call.method, call.url, headers=headers, **options)
    assert_answered(response, str(call))


def test_the_public_table_covers_every_operation_in_the_openapi_document(app: Any) -> None:
    """A route added without a transport test fails here rather than going unexercised."""
    documented = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }
    # Exercised by test_health_endpoints.py, which asserts far more than "it answered".
    documented -= {("GET", "/healthz"), ("GET", "/readyz")}
    assert documented == {(call.method, call.template) for call in PUBLIC_CALLS}


def test_the_internal_table_covers_every_route_on_the_worker_surface() -> None:
    """Same guard for `/internal/v1`, which is `include_in_schema=False` and so not documented."""
    mounted = {
        (method, route.path)
        for route in internal_router.routes
        for method in route.methods  # type: ignore[attr-defined]
    }
    assert mounted == {(call.method, call.template) for call in INTERNAL_CALLS}


def test_an_unwired_adapter_is_what_this_module_would_have_caught() -> None:
    """The negative control: with `run_repository` detached, the route 500s `missing_adapter`.

    Without this, `assert_answered` could be vacuous — it only ever observes wired apps. This
    pins that the assertion has teeth, by reproducing the exact defect the suite exists to find.
    """
    app = build_app()
    del app.state.run_repository
    response = make_client(app).get("/api/v1/runs/run-1", headers=edge_headers())

    assert response.status_code == 500
    body = response.json()
    assert body["code"] == "internal_error"
    assert body["details"]["reason_code"] == "missing_adapter"
    assert body["details"]["field"] == "run_repository"
    with pytest.raises(AssertionError):
        assert_answered(response, "GET /api/v1/runs/{run_id}")


def test_the_request_model_accepts_exactly_the_kinds_the_contract_declares() -> None:
    """The API's `JobRequest` and the contract's must agree on the `kind` enum.

    This is the guard whose absence let the defect exist: the contract is the single source of
    truth (CLAUDE.md section 7), but nothing checked this particular model against it.

    It was `xfail(strict=True)` from 2026-12-03 until teammate A narrowed the field to
    `Literal[JobKind.AGENT]`. It is now a live guard, and it is narrow on purpose -- one field of
    one model. The general form is `test_contract_model_drift.py`, which compares every
    hand-written model against its generated counterpart; this one stays because it reads the
    OpenAPI document directly rather than the generated class, so it also catches a generation
    step that silently did not run.
    """
    declared = _contract_job_kinds()
    accepted = set()
    for candidate in ("agent", "ocr", "export", "privacy"):
        try:
            JobRequest(kind=candidate)  # type: ignore[arg-type]
        except ValidationError:
            continue
        accepted.add(candidate)

    assert accepted == declared, (
        f"the contract declares kind in {sorted(declared)} but the model accepts {sorted(accepted)}"
    )


def _contract_job_kinds() -> set[str]:
    """`JobRequest.kind`'s enum, scraped from the OpenAPI document.

    Scraped with a line reader rather than a YAML parser on purpose: PyYAML is not a project
    dependency (see `evaluation/README.md` section 2), and the harness may not add one.
    """
    document = (
        Path(__file__).resolve().parents[4] / "packages/contracts/openapi/api-v1.yaml"
    ).read_text()
    marker = "\n    JobRequest:\n"
    assert marker in document, "JobRequest is no longer declared where this test expects it"
    block = document.split(marker, 1)[1]
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("kind:"):
            inside = stripped[stripped.index("[") + 1 : stripped.index("]")]
            return {value.strip() for value in inside.split(",") if value.strip()}
    raise AssertionError("JobRequest declares no `kind` property")


@pytest.mark.parametrize("kind", ["ocr", "export", "privacy"])
def test_a_non_agent_kind_is_refused_in_validation_and_never_with_a_500(
    client: TestClient, kind: str
) -> None:
    """422 `validation_failed` naming `kind`.

    These three were `xfail(strict=True)` while the route answered 500 `missing_reference`: the
    body was accepted by a model typed `kind: JobKind`, reached `jobs.service.create_job`, and
    failed there because an OCR / export / privacy message needs references `JobRequest` has no
    field for. Teammate A narrowed the field to `Literal[JobKind.AGENT]` and the refusal moved
    into validation, where a client can act on it. Measured now: 422 for all three, 202 for
    `agent`. The assertions below are unchanged from when they were failing -- only the markers
    were removed.

    The judgement the lead asked for -- a bare schema 422, or a typed refusal naming the route
    that does own this kind -- is answered here as **the 422**, deliberately:

    * narrowing the type makes the model match the contract, so nothing downstream has to keep
      handling three kinds that can no longer arrive. A hand-written guard leaves `JobRequest`
      permanently wider than its own contract;
    * "which route instead" is already written into the contract's own `JobRequest` description
      (openapi/api-v1.yaml:494-507), so every client gets it from the generated client and the
      published document -- not only the clients that trigger the error;
    * an error message is a second place to maintain the same guidance, and the copy that drifts
      is the one that eventually names the wrong route.

    A typed refusal is defensible and costs one branch; it is simply the weaker of two good
    options once the contract already carries the guidance.
    """
    response = client.post(
        "/api/v1/jobs",
        json={"kind": kind, "document_id": "doc-1"},
        headers=edge_headers(**{"Idempotency-Key": f"kind-{kind}"}),
    )

    assert response.status_code == 422, response.text[:300]
    body = response.json()
    assert body["code"] == "validation_failed"
    assert "kind" in body["details"]["field"]


def test_an_agent_job_still_succeeds(client: TestClient) -> None:
    """The narrowing must not take the one kind this route does own with it."""
    response = client.post(
        "/api/v1/jobs",
        json={"kind": "agent", "subject": "which clauses changed?"},
        headers=edge_headers(**{"Idempotency-Key": "kind-agent"}),
    )

    assert response.status_code == 202
    assert response.json()["kind"] == "agent"
    assert response.json()["run_id"]


def test_the_other_three_kinds_each_have_a_route_that_does_own_them(app: Any) -> None:
    """The contract's claim, checked: every kind removed from `JobRequest` is creatable elsewhere.

    Without this, narrowing the enum could silently remove the only way to create a job kind.
    """
    paths = app.openapi()["paths"]

    assert "/api/v1/documents" in paths and "post" in paths["/api/v1/documents"]
    assert "/api/v1/exports" in paths and "post" in paths["/api/v1/exports"]
    assert "/api/v1/privacy/rights-requests" in paths
    assert "post" in paths["/api/v1/privacy/rights-requests"]
    # And `Job.kind` must still report all four, because jobs of all four kinds exist.
    assert set(JobKind) == {JobKind.AGENT, JobKind.OCR, JobKind.EXPORT, JobKind.PRIVACY}

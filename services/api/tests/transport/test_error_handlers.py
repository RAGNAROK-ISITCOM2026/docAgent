"""The three exception handlers in `factory.create_app`, and the envelope they produce.

`tests/unit/test_error_envelope.py` tests `errors.error_envelope` as a function and checks its
codes against `schemas/common/error.json`. It cannot test the handlers: those are registered on
a FastAPI app and only run when a request raises. So the shape was verified and the *delivery*
of it was not -- including the thing that matters most, which is that a raw traceback never
escapes and that `_safe_details` is what reaches the wire.

The three handlers, and the fourth writer that is not one:
  1. `DocAgentError`          -> the domain status, plus Retry-After when the error carries one
  2. `RequestValidationError` -> 422, field NAMES only (pydantic's own message echoes the input)
  3. `Exception`              -> 500 `internal_error` with a fixed message
  4. the middleware's `_refuse`, which writes the envelope for an error raised BEFORE routing
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from transport_harness import TENANT_A, build_app, edge_headers, make_client

from app.errors import (
    NotFound,
    QuotaExceeded,
    ValidationFailed,
    error_envelope,
    http_status_for,
)

ENVELOPE_KEYS = {"code", "message", "retryable", "correlation_id"}


def assert_is_envelope(body: Any) -> None:
    """`{code, message, retryable, correlation_id}` plus optional `details`/`retry_after_seconds`."""
    assert isinstance(body, dict)
    assert ENVELOPE_KEYS <= set(body)
    assert set(body) <= ENVELOPE_KEYS | {"details", "retry_after_seconds"}
    assert isinstance(body["code"], str) and body["code"]
    assert isinstance(body["message"], str) and len(body["message"]) <= 512
    assert isinstance(body["retryable"], bool)
    assert isinstance(body["correlation_id"], str) and body["correlation_id"]


# --- handler 1: DocAgentError ----------------------------------------------------------------


def test_a_domain_error_becomes_its_declared_status_and_envelope(client: TestClient) -> None:
    """`NotFound` -> 404, in the one error shape."""
    response = client.get("/api/v1/jobs/job-missing", headers=edge_headers())

    assert response.status_code == 404
    body = response.json()
    assert_is_envelope(body)
    assert body["code"] == "not_found"
    assert body["retryable"] is False


def test_a_domain_error_carries_the_correlation_id_in_a_header_too(client: TestClient) -> None:
    """The operator correlates from the header without parsing the body."""
    response = client.get("/api/v1/jobs/job-missing", headers=edge_headers())

    assert response.headers["x-correlation-id"] == response.json()["correlation_id"]


def test_retry_after_is_emitted_as_a_header_when_the_error_carries_one() -> None:
    """A retryable refusal tells the client when, not just that."""
    app = build_app()

    @app.get("/api/v1/_probe_quota")
    async def probe() -> None:
        raise QuotaExceeded("over quota", retry_after_seconds=42)

    response = make_client(app).get("/api/v1/_probe_quota", headers=edge_headers())

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "42"
    body = response.json()
    assert body["retry_after_seconds"] == 42
    assert body["retryable"] is True


def test_a_domain_error_without_retry_after_emits_no_such_header(client: TestClient) -> None:
    """The header appears only when the error actually names a delay."""
    response = client.get("/api/v1/jobs/job-missing", headers=edge_headers())

    assert "Retry-After" not in response.headers
    assert "retry_after_seconds" not in response.json()


# --- handler 2: RequestValidationError ---------------------------------------------------------


def test_a_malformed_body_is_422_with_field_names_only(client: TestClient) -> None:
    """Pydantic's own message echoes the rejected input, which may be document content."""
    response = client.post(
        "/api/v1/jobs",
        json={"kind": "not-a-kind"},
        headers=edge_headers(**{"Idempotency-Key": "bad-body"}),
    )

    assert response.status_code == 422
    body = response.json()
    assert_is_envelope(body)
    assert body["code"] == "validation_failed"
    assert "kind" in body["details"]["field"]


def test_the_rejected_value_is_not_echoed_back(client: TestClient) -> None:
    """The canary is a value that would be content if this were a real document field."""
    canary = "SECRET-CANARY-VALUE-7f3a"
    response = client.post(
        "/api/v1/jobs",
        json={"kind": canary},
        headers=edge_headers(**{"Idempotency-Key": "canary-body"}),
    )

    assert response.status_code == 422
    assert canary not in response.text


def test_a_missing_required_body_is_also_422(client: TestClient) -> None:
    """No body at all is a client error, never a 500."""
    response = client.post("/api/v1/jobs", headers=edge_headers(**{"Idempotency-Key": "no-body"}))

    assert response.status_code == 422
    assert_is_envelope(response.json())


def test_the_validation_field_list_is_bounded(client: TestClient) -> None:
    """A body with many bad fields must not produce an unbounded log or response string."""
    response = client.post(
        "/api/v1/privacy/rights-requests",
        json={f"field_{index}": "x" * 50 for index in range(60)},
        headers=edge_headers(**{"Idempotency-Key": "many-fields"}),
    )

    assert response.status_code == 422
    assert len(response.json()["details"]["field"]) <= 128


# --- handler 3: the unexpected exception -------------------------------------------------------


def test_an_unexpected_exception_becomes_a_fixed_internal_error() -> None:
    """A raw `str(exc)` could carry a filename, a DSN or a fragment of document text."""
    app = build_app()
    leaky = "/srv/tenant-a/invoices/facture-2026.pdf and password=hunter2"

    @app.get("/api/v1/_probe_boom")
    async def probe() -> None:
        raise RuntimeError(leaky)

    response = make_client(app).get("/api/v1/_probe_boom", headers=edge_headers())

    assert response.status_code == 500
    body = response.json()
    assert_is_envelope(body)
    assert body["code"] == "internal_error"
    assert body["message"] == "internal error"
    assert body["retryable"] is False
    assert "details" not in body
    assert leaky not in response.text
    assert "Traceback" not in response.text
    assert "RuntimeError" not in response.text


def test_an_unexpected_exception_still_carries_a_correlation_id() -> None:
    """A 500 an operator cannot correlate is a 500 nobody can investigate."""
    app = build_app()

    @app.get("/api/v1/_probe_boom2")
    async def probe() -> None:
        raise ZeroDivisionError("1/0")

    response = make_client(app).get("/api/v1/_probe_boom2", headers=edge_headers())

    assert response.json()["correlation_id"] not in ("", "unbound")


# --- writer 4: the middleware, before routing ---------------------------------------------------


def test_an_error_raised_before_routing_still_arrives_as_an_envelope(
    outside_client: TestClient,
) -> None:
    """`_refuse` is the outermost writer, so nothing escapes as a traceback."""
    response = outside_client.get("/api/v1/documents", headers=edge_headers())

    assert response.status_code == 403
    assert response.headers["content-type"] == "application/json"
    assert_is_envelope(response.json())
    assert response.headers["x-correlation-id"] == response.json()["correlation_id"]


def test_the_middleware_envelope_declares_its_content_length(
    outside_client: TestClient,
) -> None:
    """Written by hand at the ASGI level, so the length is the module's own responsibility."""
    response = outside_client.get("/api/v1/documents", headers=edge_headers())

    assert int(response.headers["content-length"]) == len(response.content)


def test_an_unknown_path_under_the_prefix_is_404_not_403(client: TestClient) -> None:
    """Routing still happens for an authenticated caller; a wrong path is simply not there."""
    response = client.get("/api/v1/no-such-route", headers=edge_headers())

    assert response.status_code == 404


# --- `_safe_details` is the allowlist the wire sees ---------------------------------------------


def test_details_survive_only_through_the_safe_details_allowlist() -> None:
    """Identifiers, counts, booleans and field NAMES. A detail quoting a value would leak it."""
    app = build_app()

    class Leaky:
        def __repr__(self) -> str:  # pragma: no cover - must never be called
            return "REPR-LEAK-document text here"

    @app.get("/api/v1/_probe_details")
    async def probe() -> None:
        raise NotFound(
            "nope",
            document_id="doc-1",
            page_count=7,
            truncated=True,
            nothing=None,
            ratio=0.5,
            pages=[3, 1, 2],
            object_value=Leaky(),
            long_text="x" * 400,
        )

    response = make_client(app).get("/api/v1/_probe_details", headers=edge_headers())
    details = response.json()["details"]

    assert details["document_id"] == "doc-1"
    assert details["page_count"] == 7
    assert details["truncated"] is True
    assert details["nothing"] is None
    assert details["ratio"] == 0.5
    # A collection becomes a bounded, sorted, comma-joined string of its items.
    assert details["pages"] == "1,2,3"
    # Anything else becomes its TYPE NAME, never its repr.
    assert details["object_value"] == "Leaky"
    assert "REPR-LEAK" not in response.text
    # Strings are capped at 128 characters.
    assert len(details["long_text"]) == 128


def test_the_message_is_capped_at_the_declared_length() -> None:
    """`MAX_MESSAGE_LENGTH`, enforced on the wire and not only in the helper."""
    app = build_app()

    @app.get("/api/v1/_probe_long")
    async def probe() -> None:
        raise ValidationFailed("m" * 5000, field="x")

    response = make_client(app).get("/api/v1/_probe_long", headers=edge_headers())

    assert len(response.json()["message"]) == 512


# --- the handlers agree with the pure functions --------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        NotFound("a"),
        ValidationFailed("b", field="f"),
        QuotaExceeded("c"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_the_handler_status_matches_http_status_for(error: Exception) -> None:
    """One mapping, used by both the handler and the middleware. Drift here is a split brain."""
    app = build_app()

    @app.get("/api/v1/_probe_status")
    async def probe() -> None:
        raise error

    response = make_client(app).get("/api/v1/_probe_status", headers=edge_headers())

    assert response.status_code == http_status_for(error)
    assert response.json() == {
        **error_envelope(error, correlation_id=response.json()["correlation_id"]),
    }


def test_no_error_response_in_this_module_mentions_a_tenant_id(client: TestClient) -> None:
    """An error envelope is not an audit record; the tenant belongs in the log, not the body."""
    responses = [
        client.get("/api/v1/jobs/job-missing", headers=edge_headers()),
        client.get("/api/v1/documents/doc-missing", headers=edge_headers()),
        client.get("/api/v1/reports/run-missing", headers=edge_headers()),
    ]

    for response in responses:
        assert TENANT_A not in response.text

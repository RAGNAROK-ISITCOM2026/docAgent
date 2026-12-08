"""`qdrant.chunks` erasure: delete a document's points, count them exactly, never report a false zero.

The eraser is tested against a fake `VectorPoints`; the HTTP adapter against `httpx.MockTransport`
(skipped where httpx, an `adapters` extra, is absent). No test reaches a real Qdrant. The key
below is an inert placeholder, asserted never to reach a log line.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import pytest

from app.core.qdrant_points import (
    COLLECTION_MISSING,
    QdrantError,
    QdrantPoints,
    build_qdrant_points,
    document_filter,
)
from app.core.secrets import SecretUnavailable
from app.core.settings import load_settings
from app.privacy.erasure import ErasureTarget
from app.privacy.erasure_stores import build_erasers, unwired_stores
from app.privacy.erasure_vectors import QdrantChunksEraser
from app.privacy.schemas import RightsScope, StoreAction, StoreState

TENANT_A = "00000000-0000-4000-8000-0000000000a1"
TENANT_B = "00000000-0000-4000-8000-0000000000b2"
DOCUMENT = "doc_1"
KEY_VAR = "TEST_QDRANT_KEY"
KEY_VALUE = "test-qdrant-key-not-real"
ENV = {
    "API_ENV": "test",
    "API_TRUSTED_PROXY_CIDRS": "10.20.0.0/24",
    "API_DB_DSN_REF": "DOCAGENT_DB_DSN",
    "API_REDIS_URL_REF": "DOCAGENT_REDIS_URL",
    "API_RABBITMQ_URL_REF": "DOCAGENT_RABBITMQ_URL",
    "QDRANT_URL": "http://qdrant.invalid:6333",
    "API_QDRANT_API_KEY_REF": KEY_VAR,
    "QDRANT_COLLECTION": "docagent_chunks",
}


def target(scope: RightsScope = RightsScope.DOCUMENT, tenant: str = TENANT_A) -> ErasureTarget:
    return ErasureTarget(
        tenant_id=tenant,
        request_id="req_1",
        scope=scope,
        action=StoreAction.DELETE,
        document_id=DOCUMENT if scope is RightsScope.DOCUMENT else None,
        subject_ref="user_1" if scope is RightsScope.SUBJECT else None,
    )


class FakePoints:
    def __init__(self, *, residual: int = 0, raises: BaseException | None = None) -> None:
        self.residual = residual
        self.raises = raises
        self.calls: list[tuple[str, str, str]] = []

    async def delete_document(self, *, tenant_id: str, document_id: str) -> None:
        self.calls.append(("delete", tenant_id, document_id))
        if self.raises is not None:
            raise self.raises

    async def count_document(self, *, tenant_id: str, document_id: str) -> int:
        self.calls.append(("count", tenant_id, document_id))
        return self.residual


# --------------------------------------------------------------------------------- the eraser


def test_delete_then_exact_count_is_a_timestamped_proof() -> None:
    points = FakePoints()
    proof = asyncio.run(QdrantChunksEraser(points).erase(target()))
    assert proof.state is StoreState.DONE
    assert proof.residual_count == 0 and proof.verified_at is not None
    assert points.calls == [("delete", TENANT_A, DOCUMENT), ("count", TENANT_A, DOCUMENT)]


def test_surviving_points_are_reported_as_measured() -> None:
    proof = asyncio.run(QdrantChunksEraser(FakePoints(residual=3)).erase(target()))
    assert proof.state is StoreState.DONE and proof.residual_count == 3


@pytest.mark.parametrize("scope", [RightsScope.SUBJECT, RightsScope.CORPUS])
def test_a_scope_vectors_are_not_keyed_by_is_refused_without_touching_the_store(
    scope: RightsScope,
) -> None:
    points = FakePoints()
    proof = asyncio.run(QdrantChunksEraser(points).erase(target(scope)))
    assert proof.state is StoreState.UNVERIFIABLE
    assert proof.error_code == "scope_not_supported"
    assert points.calls == []


def test_a_missing_collection_is_unverifiable_never_a_zero() -> None:
    points = FakePoints(raises=QdrantError(COLLECTION_MISSING))
    proof = asyncio.run(QdrantChunksEraser(points).erase(target()))
    assert proof.state is StoreState.UNVERIFIABLE
    assert proof.error_code == COLLECTION_MISSING and proof.residual_count is None


def test_a_transport_failure_is_a_failed_store_with_a_stable_code() -> None:
    proof = asyncio.run(
        QdrantChunksEraser(FakePoints(raises=QdrantError("qdrant_unreachable"))).erase(target())
    )
    assert proof.state is StoreState.FAILED and proof.error_code == "qdrant_unreachable"


def test_an_uncoded_exception_never_leaks_its_text() -> None:
    raised = RuntimeError(f"boom {KEY_VALUE} {DOCUMENT}")
    proof = asyncio.run(QdrantChunksEraser(FakePoints(raises=raised)).erase(target()))
    assert proof.state is StoreState.FAILED and proof.error_code == "runtimeerror"


def test_build_erasers_wires_qdrant_only_when_given_points() -> None:
    assert "qdrant.chunks" in unwired_stores(build_erasers())
    erasers = build_erasers(vector_points=FakePoints())
    assert isinstance(erasers["qdrant.chunks"], QdrantChunksEraser)
    assert "qdrant.chunks" not in unwired_stores(erasers)


# ------------------------------------------------------------------------------- the adapter


def test_the_filter_always_names_both_tenant_and_document() -> None:
    assert document_filter(tenant_id=TENANT_A, document_id=DOCUMENT) == {
        "must": [
            {"key": "tenant_id", "match": {"value": TENANT_A}},
            {"key": "document_id", "match": {"value": DOCUMENT}},
        ]
    }
    for tenant_id, document_id in ((TENANT_A, ""), ("", DOCUMENT)):
        with pytest.raises(QdrantError) as excinfo:
            document_filter(tenant_id=tenant_id, document_id=document_id)
        assert excinfo.value.code == "qdrant_filter_incomplete"


Handler = Callable[[Any], Any]


def _adapter(handler: Handler, monkeypatch: pytest.MonkeyPatch) -> QdrantPoints:
    httpx = pytest.importorskip("httpx")
    monkeypatch.setenv(KEY_VAR, KEY_VALUE)
    points = build_qdrant_points(load_settings(ENV), transport=httpx.MockTransport(handler))
    assert points is not None
    return points


def _recording(seen: list[Any], count: int = 0) -> Handler:
    httpx = pytest.importorskip("httpx")

    def handler(request: Any) -> Any:
        seen.append(request)
        if request.url.path.endswith("/count"):
            return httpx.Response(200, json={"result": {"count": count}, "status": "ok"})
        return httpx.Response(200, json={"result": {"status": "completed"}, "status": "ok"})

    return handler


def test_the_eraser_over_http_sends_scoped_exact_authenticated_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []
    points = _adapter(_recording(seen), monkeypatch)
    proof = asyncio.run(QdrantChunksEraser(points).erase(target()))
    assert proof.state is StoreState.DONE and proof.residual_count == 0

    delete, count = seen
    assert delete.method == count.method == "POST"
    assert delete.url.path == "/collections/docagent_chunks/points/delete"
    assert delete.url.params["wait"] == "true"
    assert count.url.path == "/collections/docagent_chunks/points/count"
    for request in seen:
        assert request.headers["api-key"] == KEY_VALUE
        body = json.loads(request.content)
        assert body["filter"] == document_filter(tenant_id=TENANT_A, document_id=DOCUMENT)
    assert json.loads(count.content)["exact"] is True


def test_one_tenants_erasure_never_names_another_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    points = _adapter(_recording(seen), monkeypatch)
    asyncio.run(QdrantChunksEraser(points).erase(target(tenant=TENANT_B)))
    for request in seen:
        must = json.loads(request.content)["filter"]["must"]
        assert {"key": "tenant_id", "match": {"value": TENANT_B}} in must
        assert TENANT_A not in request.content.decode()


def test_a_residual_count_from_qdrant_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    points = _adapter(_recording([], count=5), monkeypatch)
    proof = asyncio.run(QdrantChunksEraser(points).erase(target()))
    assert proof.state is StoreState.DONE and proof.residual_count == 5


def _status(code: int, body: Any = None) -> Handler:
    httpx = pytest.importorskip("httpx")
    return lambda request: httpx.Response(code, json=body if body is not None else {})


def _raising(name: str) -> Handler:
    httpx = pytest.importorskip("httpx")

    def handler(request: Any) -> Any:
        raise getattr(httpx, name)(f"failed for {KEY_VALUE}", request=request)

    return handler


@pytest.mark.parametrize(
    ("make_handler", "state", "code"),
    [
        (lambda: _status(404), StoreState.UNVERIFIABLE, COLLECTION_MISSING),
        (lambda: _status(401), StoreState.FAILED, "qdrant_unauthorised"),
        (lambda: _status(500), StoreState.FAILED, "qdrant_refused"),
        (lambda: _status(200, {"result": {}}), StoreState.FAILED, "qdrant_bad_response"),
        (lambda: _raising("ConnectTimeout"), StoreState.FAILED, "qdrant_timeout"),
        (lambda: _raising("ConnectError"), StoreState.FAILED, "qdrant_unreachable"),
    ],
)
def test_every_qdrant_failure_becomes_a_coded_verdict_and_logs_no_secret(
    make_handler: Callable[[], Handler],
    state: StoreState,
    code: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    points = _adapter(make_handler(), monkeypatch)
    with caplog.at_level(logging.DEBUG):
        proof = asyncio.run(QdrantChunksEraser(points).erase(target()))
    assert proof.state is state and proof.error_code == code
    emitted = " ".join(record.getMessage() for record in caplog.records)
    assert KEY_VALUE not in emitted and TENANT_A not in emitted and DOCUMENT not in emitted


def test_an_invalid_collection_name_is_refused_by_the_adapter() -> None:
    with pytest.raises(QdrantError) as excinfo:
        QdrantPoints(url="http://qdrant.invalid", collection="../admin", client=object())
    assert excinfo.value.code == "qdrant_collection_invalid"


def test_no_url_means_no_adapter() -> None:
    no_qdrant = {k: v for k, v in ENV.items() if not k.startswith(("QDRANT_", "API_QDRANT"))}
    assert build_qdrant_points(load_settings(no_qdrant)) is None


def test_an_empty_key_variable_refuses_to_build(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("httpx")
    monkeypatch.delenv(KEY_VAR, raising=False)
    with pytest.raises(SecretUnavailable):
        build_qdrant_points(load_settings(ENV))

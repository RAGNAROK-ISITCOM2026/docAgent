"""The export worker's ports over `/internal/v1/exports`, driven through httpx.MockTransport.

Pinned: the API's report (as `orchestrator.projection` writes it) round-trips into the shared
`Report`, `required` included; the permissions answer only for the run just fetched (fails
closed otherwise); a 409 on the result is a refusal, never a retry; a 5xx is transient; a 409 on
the artefact refuses rather than overwrites; an unknown export is acknowledged, not rendered; and
the entrypoint refuses to start, exit 78, on a missing setting or an out-of-budget heartbeat.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from docagent_shared.ids import RunId

from export import entrypoint
from export.adapters import (
    MAX_SOURCE_OCTETS,
    InternalArtifactSink,
    InternalExportLedger,
    InternalExportSource,
    InternalExportSourceDocument,
)
from export.errors import ExportForbiddenError, RendererUnavailableError
from export.jobs import ExportJobError, ExportResultUnavailable, ExportSinkUnavailable
from export.model import ExportFormat
from export.renderers import RenderedArtifact
from orchestrator.adapters.internal_api import InternalApiClient, InternalApiSettings
from orchestrator.errors import RunInputUnavailable, WorkerConfigError
from orchestrator.projection import project_report

from .factories import NOW, TENANT_A, FakeLogger, cited_section, ctx, report, spec

RUN = RunId("run-0001")
EXPORT = "job-0123456789abcdef"
Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler) -> InternalApiClient:
    client = InternalApiClient(
        InternalApiSettings(base_url="http://api:8000", service_id="worker-export"),
        logger=FakeLogger(),
    )
    # Same classification code, no socket: only the transport is swapped.
    client._client = httpx.Client(
        base_url="http://api:8000/internal/v1",
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
        headers={"Remote-Service": "worker-export"},
    )
    return client


def _answer(status: int, payload: object = None) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(status) if payload is None else httpx.Response(status, json=payload)

    return handle


def _result_payload(run_id: str = str(RUN)) -> dict[str, Any]:
    first = cited_section("s1").model_copy(update={"spec": spec("s1", required=True)})
    second = cited_section("s2").model_copy(update={"spec": spec("s2", required=False)})
    built = report(first, second).model_copy(update={"run_id": RunId(run_id)})
    return {
        "report": project_report(built),
        "validation": {
            "schema_id": "api-v1#Report",
            "valid": True,
            "error_count": 0,
            "validated_at": NOW.isoformat(),
        },
        "review": {
            "review_record_id": "review-run-0001",
            "decision": "approve",
            "reviewer_id": "user-reviewer",
            "decided_at": NOW.isoformat(),
        },
        "ctx": {
            "user_id": "user-1",
            "roles": ["editor"],
            "acl_version": "acl-v1",
            "corpus_id": "corpus-main",
            "run_id": str(RUN),
            "correlation_id": "corr-0001",
        },
        "permissions": [
            {"document_id": "doc-1", "version_id": "ver-1", "allowed": True, "frozen": False}
        ],
    }


def _fetch(source: InternalExportSource) -> Any:
    return source.fetch("run:run-0001", export_id=EXPORT, run_id=RUN, tenant_id=TENANT_A)


# --------------------------------------------------------------------------- the result


def test_the_api_report_round_trips_into_the_shared_report_with_required_kept() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_result_payload())

    source = InternalExportSource(_client(handle), logger=FakeLogger())

    result = _fetch(source)

    assert [s.spec.section_id for s in result.report.sections] == ["s1", "s2"]
    assert [s.spec.required for s in result.report.sections] == [True, False]
    assert result.ctx.user_id == "user-1"
    assert seen[0].url.path == f"/internal/v1/exports/{EXPORT}/result"
    assert seen[0].headers["X-Tenant-Id"] == str(TENANT_A)


def test_permissions_answer_only_for_the_run_just_fetched() -> None:
    source = InternalExportSource(_client(_answer(200, _result_payload())), logger=FakeLogger())
    assert source.permissions(ctx=ctx(), sources=()) == ()  # nothing fetched yet

    _fetch(source)

    assert [p.document_id for p in source.permissions(ctx=ctx(), sources=())] == ["doc-1"]
    other = ctx(run_id=RunId("run-other"))
    assert source.permissions(ctx=other, sources=()) == ()


def test_a_withdrawn_approval_is_a_refusal_not_a_retry() -> None:
    source = InternalExportSource(
        _client(_answer(409, {"code": "review_required"})), logger=FakeLogger()
    )

    with pytest.raises(ExportForbiddenError):
        _fetch(source)


def test_a_server_fault_on_the_result_is_transient() -> None:
    source = InternalExportSource(_client(_answer(503)), logger=FakeLogger())

    with pytest.raises(ExportResultUnavailable):
        _fetch(source)


def test_a_result_naming_another_run_is_refused() -> None:
    source = InternalExportSource(
        _client(_answer(200, _result_payload(run_id="run-other"))), logger=FakeLogger()
    )

    with pytest.raises(ExportJobError):
        _fetch(source)


# --------------------------------------------------------------------------- the artefact


class _Manifest:
    """The two members `InternalArtifactSink.put` reads; the manifest model is tested elsewhere."""

    export_id = EXPORT

    def model_dump(self, *, mode: str) -> dict[str, Any]:
        assert mode == "json"
        return {"run_id": str(RUN), "tenant_id": str(TENANT_A)}


def _artifact() -> RenderedArtifact:
    return RenderedArtifact(format=ExportFormat.PDF, media_type="application/pdf", content=b"%PDF")


def test_the_artefact_and_its_manifest_go_in_one_put() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"stored": True})

    InternalArtifactSink(_client(handle)).put(_Manifest(), _artifact(), ctx=ctx())  # type: ignore[arg-type]

    body = json.loads(seen[0].content)
    assert seen[0].method == "PUT"
    assert base64.b64decode(body["content_b64"]) == b"%PDF"
    assert body["manifest"]["run_id"] == str(RUN)


@pytest.mark.parametrize(
    ("status", "error"),
    [(409, ExportJobError), (500, ExportSinkUnavailable)],
    ids=["different-bytes", "server-fault"],
)
def test_a_stored_conflict_is_refused_and_a_fault_is_transient(
    status: int, error: type[Exception]
) -> None:
    sink = InternalArtifactSink(_client(_answer(status)))

    with pytest.raises(error):
        sink.put(_Manifest(), _artifact(), ctx=ctx())  # type: ignore[arg-type]


# --------------------------------------------------------------------------- the ledger


def test_a_claim_returns_the_api_verdict() -> None:
    ledger = InternalExportLedger(
        _client(_answer(200, {"claimed": True, "export_id": EXPORT, "attempt": 1})),
        logger=FakeLogger(),
    )

    assert ledger.claim(EXPORT, tenant_id=TENANT_A, attempt=1) is True


def test_an_unknown_export_is_acknowledged_and_never_rendered() -> None:
    logger = FakeLogger()
    ledger = InternalExportLedger(_client(_answer(404)), logger=logger)

    assert ledger.claim(EXPORT, tenant_id=TENANT_A, attempt=1) is False
    assert [event for _, event, _ in logger.records] == ["export.claim_unknown"]


def test_a_held_lease_is_transient_and_an_unreadable_verdict_is_requeued() -> None:
    held = InternalExportLedger(_client(_answer(423)), logger=FakeLogger())
    with pytest.raises(RunInputUnavailable):
        held.claim(EXPORT, tenant_id=TENANT_A, attempt=2)

    garbled = InternalExportLedger(_client(_answer(200, {"claimed": "yes"})), logger=FakeLogger())
    with pytest.raises(ExportResultUnavailable):
        garbled.claim(EXPORT, tenant_id=TENANT_A, attempt=1)


def test_finish_settles_with_the_failure_code() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"settled": True})

    InternalExportLedger(_client(handle), logger=FakeLogger()).finish(
        EXPORT, tenant_id=TENANT_A, failed=True, failure_code="renderer_unavailable"
    )

    assert seen[0].method == "PATCH"
    assert json.loads(seen[0].content) == {
        "terminal": True,
        "failed": True,
        "failure_code": "renderer_unavailable",
    }


# --------------------------------------------------------------------------- the source


SOURCE_PDF = b"%PDF-1.7\n% stand-in original\n%%EOF\n"


def _source_answer(
    content: bytes = SOURCE_PDF, *, sha: str | None = None, drop: str | None = None
) -> Handler:
    headers = {
        "content-type": "application/pdf",
        "x-document-id": "doc-1",
        "x-version-id": "ver-1",
        "x-content-sha256": sha or "sha256:" + hashlib.sha256(content).hexdigest(),
    }
    if drop:
        headers.pop(drop)
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=content, headers=headers)

    handle.seen = seen  # type: ignore[attr-defined]
    return handle


def _fetch_source(handler: Handler) -> Any:
    return InternalExportSourceDocument(_client(handler)).fetch(
        export_id=EXPORT, run_id=RUN, tenant_id=TENANT_A
    )


def test_the_source_is_read_from_its_route_with_the_tenant_and_verified() -> None:
    handler = _source_answer()

    source = _fetch_source(handler)

    request = handler.seen[0]  # type: ignore[attr-defined]
    assert (request.method, request.url.path) == ("GET", f"/internal/v1/exports/{EXPORT}/source")
    assert request.headers["x-tenant-id"] == str(TENANT_A)
    assert (source.document_id, source.version_id, source.content) == ("doc-1", "ver-1", SOURCE_PDF)


def test_bytes_that_do_not_match_their_digest_are_not_rendered() -> None:
    with pytest.raises(ExportResultUnavailable):
        _fetch_source(_source_answer(sha="sha256:" + "0" * 64))


def test_a_source_without_its_identifiers_breaks_the_contract() -> None:
    with pytest.raises(ExportJobError):
        _fetch_source(_source_answer(drop="x-version-id"))


def test_an_oversized_source_is_refused_naming_classique() -> None:
    with pytest.raises(RendererUnavailableError) as caught:
        _fetch_source(_source_answer(b"%PDF-" + b"0" * MAX_SOURCE_OCTETS))
    assert caught.value.details["available_alternative"] == "classique"


def _envelope(code: str, reason: str | None = None) -> dict[str, Any]:
    details: dict[str, Any] = {} if reason is None else {"reason_code": reason}
    return {"code": code, "message": "refused", "retryable": False, "details": details}


@pytest.mark.parametrize(
    ("status", "payload", "error"),
    [
        (404, _envelope("not_found"), ExportForbiddenError),
        (409, _envelope("conflict", "source_not_pdf"), RendererUnavailableError),
        (409, _envelope("conflict", "source_sensitive"), RendererUnavailableError),
        (409, _envelope("review_required"), ExportForbiddenError),
        (409, _envelope("conflict", "export_not_leased"), ExportResultUnavailable),
        (409, _envelope("conflict", "Free Text <b>"), ExportJobError),
        (409, {"not": "an envelope"}, ExportJobError),
        (503, _envelope("storage_unavailable"), ExportResultUnavailable),
        (422, _envelope("validation_failed"), ExportJobError),
    ],
    ids=[
        "acl-denied",
        "not-a-pdf",
        "sensitive",
        "review-withdrawn",
        "lease-lost",
        "reason-not-a-code",
        "no-envelope",
        "outage",
        "contract",
    ],
)
def test_the_source_status_maps_to_a_verdict_or_a_retry(
    status: int, payload: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error) as caught:
        _fetch_source(_answer(status, payload))
    if error is RendererUnavailableError:
        assert caught.value.details["available_alternative"] == "classique"  # type: ignore[attr-defined]
        assert caught.value.details["reason"] == payload["details"]["reason_code"]  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- the entrypoint


def test_the_entrypoint_refuses_to_start_without_the_broker_or_the_api(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("RABBITMQ_URL", "INTERNAL_API_URL"):
        monkeypatch.delenv(name, raising=False)

    assert entrypoint.main() == entrypoint.EX_CONFIG
    err = capsys.readouterr().err
    assert "RABBITMQ_URL" in err and "INTERNAL_API_URL" in err


@pytest.mark.parametrize(
    "interval", ["0", "31", "fast"], ids=["zero", "over-budget", "not-a-number"]
)
def test_a_heartbeat_outside_the_liveness_budget_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, interval: str
) -> None:
    monkeypatch.setenv("RABBITMQ_URL", "amqp://unused")
    monkeypatch.setenv("INTERNAL_API_URL", "http://api:8000")
    monkeypatch.setenv("WORKER_HEARTBEAT_PATH", str(tmp_path / "healthz"))
    monkeypatch.setenv("WORKER_HEARTBEAT_INTERVAL_SECONDS", interval)

    with pytest.raises(WorkerConfigError):
        entrypoint.build_heartbeat(dict(os.environ))
    assert entrypoint.main() == entrypoint.EX_CONFIG


def test_the_heartbeat_is_stamped_on_every_poll(tmp_path: Path) -> None:
    class Inner:
        def next_message(self, *, timeout_seconds: float) -> None:
            del timeout_seconds

    heartbeat = entrypoint.build_heartbeat({"WORKER_HEARTBEAT_PATH": str(tmp_path / "healthz")})
    consumer = entrypoint.HeartbeatConsumer(Inner(), heartbeat)

    consumer.next_message(timeout_seconds=0.0)

    assert (tmp_path / "healthz").exists()

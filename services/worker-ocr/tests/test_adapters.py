"""The transport adapters: tenant scoping, the fail-closed scanner, and credential hygiene.

No socket is opened anywhere in this file. What is tested is the part that decides security:
which key a tenant's job can address, which scanner answer may become `CLEAN`, what leaves in a
callback body, and whether a credential can reach a log field.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any

import pytest
from pydantic import ValidationError

from conftest import TENANT_A, TENANT_B
from worker_ocr.amqp import PREFETCH_ENV, URL_ENV, AmqpConfig
from worker_ocr.antivirus import SCANNER_ID, ClamdAntivirus, _state_from
from worker_ocr.callback import (
    BASE_URL_ENV,
    CallbackConfig,
    CallbackRefusedError,
    CallbackUnavailableError,
    HttpOcrCallback,
    _body,
)
from worker_ocr.errors import WorkerConfigError
from worker_ocr.objectstore import (
    ACCESS_KEY_ENV,
    DOCUMENTS_BUCKET_ENV,
    ENDPOINT_ENV,
    QUARANTINE_BUCKET_ENV,
    SECRET_KEY_ENV,
    S3Config,
    S3ObjectStore,
    StorageKeyRefusedError,
    StorageUnavailableError,
    missing_storage_env,
    sigv4_headers,
    tenant_key,
)
from worker_ocr.ports import StoredObject
from worker_ocr.validation import ScanState

_STORAGE_ENV = {
    ENDPOINT_ENV: "https://storage.internal",
    QUARANTINE_BUCKET_ENV: "docagent-quarantine",
    DOCUMENTS_BUCKET_ENV: "docagent-documents",
    ACCESS_KEY_ENV: "AKIAEXAMPLE",
    SECRET_KEY_ENV: "not-a-real-secret",
}


class FakeResponse:
    def __init__(self, status_code: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}
        self.content = b""


class RecordingClient:
    """Records what an adapter would send, so the key and the signature are inspectable."""

    def __init__(self, responses: list[Any] | None = None) -> None:
        self.responses = responses or []
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            return FakeResponse(200)
        outcome = self.responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _storage(responses: list[Any] | None = None) -> tuple[S3ObjectStore, RecordingClient]:
    config = S3Config.from_env(_STORAGE_ENV)
    assert config is not None
    client = RecordingClient(responses)
    return S3ObjectStore(config, client), client


# ------------------------------------------------------------------------- tenant scoping


def test_every_physical_key_is_prefixed_with_the_tenant() -> None:
    """The port is tenant-scoped; this prefix is what makes that more than documentation."""
    assert tenant_key("ir/doc-1/ver-1.json", TENANT_A) == f"{TENANT_A}/ir/doc-1/ver-1.json"


def test_a_key_that_already_carries_its_own_tenant_is_used_as_given() -> None:
    """The documented layout is `{tenant_id}/quarantine/{upload_id}`."""
    ref = f"{TENANT_A}/quarantine/upload-1"
    assert tenant_key(ref, TENANT_A) == ref


def test_a_job_naming_another_tenants_path_cannot_address_it() -> None:
    """The result is a key that does not exist, so the gateway refuses rather than serves."""
    key = tenant_key(f"{TENANT_B}/quarantine/upload-1", TENANT_A)
    assert key == f"{TENANT_A}/{TENANT_B}/quarantine/upload-1"
    assert key.startswith(f"{TENANT_A}/")


def test_a_traversal_segment_is_refused_rather_than_normalised() -> None:
    """`..` would climb out of the tenant prefix, which is the one thing the prefix is for."""
    for ref in ("../other/upload", "a/../../b", "a//b", "./a"):
        with pytest.raises(StorageKeyRefusedError):
            tenant_key(ref, TENANT_A)


def test_a_url_or_a_control_character_is_refused_as_a_key() -> None:
    """A presigned URL on the bus is a credential on the bus; storage keys only."""
    with pytest.raises(StorageKeyRefusedError):
        tenant_key("https://evil.example/object", TENANT_A)
    with pytest.raises(StorageKeyRefusedError):
        tenant_key("quarantine/up\x00load", TENANT_A)


def test_an_empty_ref_or_an_empty_tenant_is_refused() -> None:
    """An empty tenant would silently produce an unprefixed, global key."""
    for ref, tenant in (("", TENANT_A), ("quarantine/u1", "")):
        with pytest.raises(StorageKeyRefusedError):
            tenant_key(ref, tenant)


def test_reads_go_to_quarantine_and_writes_go_to_documents() -> None:
    """The worker-ocr identity holds exactly those two grants and no general credential."""
    store, client = _storage([FakeResponse(200, {"content-length": "12"}), FakeResponse(200)])
    store.head(f"{TENANT_A}/quarantine/upload-1", tenant_id=TENANT_A)
    store.put_json("ir/doc-1/ver-1.json", {"ir_version": "1.0"}, tenant_id=TENANT_A)
    assert "docagent-quarantine" in client.calls[0]["url"]
    assert "docagent-documents" in client.calls[1]["url"]
    assert f"/{TENANT_A}/ir/doc-1/ver-1.json" in client.calls[1]["url"]


def test_put_json_returns_the_logical_ref_not_the_physical_key() -> None:
    """PostgreSQL stores the logical ref; the tenant prefix stays inside the adapter."""
    store, _ = _storage()
    stored = store.put_json("ir/doc-1/ver-1.json", {}, tenant_id=TENANT_A)
    assert stored.object_ref == "ir/doc-1/ver-1.json"


def test_put_json_reports_the_digest_of_the_bytes_it_actually_sent() -> None:
    """`ir_sha256` must cover the stored body, or it proves nothing about the stored object.

    Asserted against the signing header rather than a literal: the digest the adapter returns and
    the digest it asked the gateway to verify have to be one number over one body. If they could
    diverge, the database would be recording integrity for bytes nobody checked.
    """
    store, client = _storage([FakeResponse(200)])
    stored = store.put_json("ir/doc-1/ver-1.json", {"ir_version": "1.0"}, tenant_id=TENANT_A)

    body = json.dumps({"ir_version": "1.0"}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    assert stored.sha256 == f"sha256:{hashlib.sha256(body).hexdigest()}"
    assert client.calls[0]["content"] == body
    assert client.calls[0]["headers"]["x-amz-content-sha256"] == stored.digest_hex


def test_a_stored_object_refuses_a_digest_that_is_not_a_sha256() -> None:
    """A zero, truncated, upper-case or unprefixed hash would be a false integrity claim."""
    for bad in ("", "sha256:", "0" * 64, f"sha256:{'0' * 63}", f"sha256:{'A' * 64}", "md5:abcd"):
        with pytest.raises(ValidationError):
            StoredObject(object_ref="ir/doc-1/ver-1.json", sha256=bad)


def test_a_stored_object_cannot_be_built_without_a_digest_at_all() -> None:
    """There is no default. Absent is a refusal, never an implicit zero."""
    with pytest.raises(ValidationError):
        StoredObject(object_ref="ir/doc-1/ver-1.json")  # type: ignore[call-arg]


def test_a_body_over_the_cap_is_refused_even_when_the_head_under_reported() -> None:
    """The declared length is the gateway's claim; the cap is ours."""
    response = FakeResponse(200)
    response.content = b"x" * 100
    store, _ = _storage([response])
    with pytest.raises(StorageKeyRefusedError):
        store.fetch(f"{TENANT_A}/quarantine/u1", tenant_id=TENANT_A, max_bytes=10)


def test_an_absent_object_is_a_refusal_and_a_broken_gateway_is_retryable() -> None:
    """`storage_unavailable` is in RETRYABLE_ERROR_CODES; a 404 verdict is not."""
    store, _ = _storage([FakeResponse(404)])
    with pytest.raises(StorageKeyRefusedError):
        store.head(f"{TENANT_A}/quarantine/u1", tenant_id=TENANT_A)
    store, _ = _storage([FakeResponse(503)])
    with pytest.raises(StorageUnavailableError) as caught:
        store.head(f"{TENANT_A}/quarantine/u1", tenant_id=TENANT_A)
    assert caught.value.code == "storage_unavailable"


def test_a_transport_failure_never_carries_the_url_into_the_error() -> None:
    """The URL holds the tenant and document ids; only the code crosses that boundary."""
    store, _ = _storage([RuntimeError("connect to 10.0.0.5 failed")])
    with pytest.raises(StorageUnavailableError) as caught:
        store.head(f"{TENANT_A}/quarantine/u1", tenant_id=TENANT_A)
    assert "10.0.0.5" not in str(caught.value)


def test_absent_object_metadata_does_not_become_a_sensitivity_claim() -> None:
    """Absent resolves to Sensitive downstream, which is the fail-closed side."""
    store, _ = _storage([FakeResponse(200, {"content-length": "9"})])
    head = store.head(f"{TENANT_A}/quarantine/u1", tenant_id=TENANT_A)
    assert head.sensitivity is None
    assert head.declared_extension is None


# ----------------------------------------------------------------------------- credentials


def test_the_signature_is_deterministic_and_signs_the_required_headers() -> None:
    """A reproducible signature is what makes the adapter testable without a gateway."""
    config = S3Config.from_env(_STORAGE_ENV)
    assert config is not None
    kwargs: dict[str, Any] = {
        "config": config,
        "method": "GET",
        "host": "storage.internal",
        "path": f"/docagent-quarantine/{TENANT_A}/quarantine/u1",
        "payload_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "now": dt.datetime(2026, 3, 4, 10, 15, 0, tzinfo=dt.UTC),
    }
    first, second = sigv4_headers(**kwargs), sigv4_headers(**kwargs)
    assert first == second
    assert first["x-amz-date"] == "20260304T101500Z"
    assert "SignedHeaders=host;x-amz-content-sha256;x-amz-date" in first["Authorization"]


def test_a_different_key_produces_a_different_signature() -> None:
    """Otherwise the signature would not bind the request to its path."""
    config = S3Config.from_env(_STORAGE_ENV)
    assert config is not None
    base: dict[str, Any] = {
        "config": config,
        "method": "GET",
        "host": "storage.internal",
        "payload_sha256": "0" * 64,
        "now": dt.datetime(2026, 3, 4, 10, 15, 0, tzinfo=dt.UTC),
    }
    one = sigv4_headers(**base, path=f"/bucket/{TENANT_A}/a")
    two = sigv4_headers(**base, path=f"/bucket/{TENANT_B}/a")
    assert one["Authorization"] != two["Authorization"]


def test_the_storage_credential_never_appears_in_a_log_field() -> None:
    """Credentials reach logs by exactly one route: someone putting them in a log field."""
    config = S3Config.from_env(_STORAGE_ENV)
    assert config is not None
    rendered = str(config.log_fields())
    assert _STORAGE_ENV[SECRET_KEY_ENV] not in rendered
    assert _STORAGE_ENV[ACCESS_KEY_ENV] not in rendered


def test_the_broker_uri_never_appears_in_a_log_field() -> None:
    """The AMQP URI carries the worker's own password."""
    config = AmqpConfig.from_env({URL_ENV: "amqp://worker:s3cr3t@rabbit:5672/docagent"})
    assert config is not None
    assert "s3cr3t" not in str(config.log_fields())


def test_a_missing_storage_grant_is_reported_by_name_only() -> None:
    """Names, never values: reporting a misconfiguration must not leak the rest of it."""
    partial = dict(_STORAGE_ENV)
    del partial[SECRET_KEY_ENV]
    assert missing_storage_env(partial) == (SECRET_KEY_ENV,)
    assert S3Config.from_env(partial) is None


# ------------------------------------------------------------------- the fail-closed gate


def test_only_an_ok_reply_becomes_clean() -> None:
    """Anything unrecognised is never CLEAN, and no flag changes that."""
    assert _state_from("stream: OK\x00") is ScanState.CLEAN
    assert _state_from("stream: Eicar-Test-Signature FOUND\x00") is ScanState.INFECTED
    assert _state_from("stream: size limit exceeded ERROR\x00") is ScanState.ERROR


def test_an_unreachable_or_unintelligible_scanner_yields_none() -> None:
    """None means could-not-reach, and None is a quarantine, not a retry."""
    for reply in (None, "", "   ", "\x00", "something else entirely", "PONG"):
        assert _state_from(reply) is None


def test_a_signature_name_never_leaves_the_verdict() -> None:
    """A clamd FOUND line names the signature and the scanned path; only the token is read."""
    assert _state_from("stream: Win.Trojan.Example-1 FOUND\x00") is ScanState.INFECTED


def test_an_unconfigured_scanner_is_absent_rather_than_permissive() -> None:
    """The composition root turns None into a startup refusal: no scanner, no processing."""
    assert ClamdAntivirus.from_env({}) is None


def test_a_unix_socket_and_a_host_port_endpoint_are_both_accepted() -> None:
    """clamd is reached either way in a real deployment."""
    assert ClamdAntivirus.from_env({"ANTIVIRUS_ENDPOINT": "unix:/run/clamav/clamd.sock"})
    assert ClamdAntivirus.from_env({"ANTIVIRUS_ENDPOINT": "clamav:3310"})
    assert ClamdAntivirus.from_env({"ANTIVIRUS_ENDPOINT": "clamav"})


def test_the_scanner_identifies_itself_in_the_verdict() -> None:
    """A verdict that cannot name its scanner cannot be re-examined later."""
    scanner = ClamdAntivirus.from_env({"ANTIVIRUS_ENDPOINT": "clamav:3310"})
    assert scanner is not None
    assert scanner.describe()["scanner_id"] == SCANNER_ID


# ---------------------------------------------------------------------------- the callback


def _port_input(**overrides: Any) -> dict[str, Any]:
    """`job.log_fields() | {"payload": ...}`, exactly as `OcrWorker.handle_job` passes it."""
    base: dict[str, Any] = {
        "tenant_id": TENANT_A,
        "correlation_id": "corr-0000001",
        "run_id": "run-1",
        "job_id": "job-1",
        "caller_kind": "service",
        # The job projection's extras. The adapter needs these two for the URL and must keep
        # all five out of the body.
        "document_id": "doc-1",
        "version_id": "ver-1",
        "ocr_profile": "auto",
        "attempt": 1,
        "language_hint_count": 2,
        "payload": {"status": "succeeded", "ir_object_ref": "ir/doc-1/ver-1.json", "page_count": 1},
    }
    return base | overrides


def test_the_report_body_is_the_routes_envelope_with_the_payload_nested() -> None:
    """This assertion used to be `"tenant_id" not in body`, on a premise that was wrong.

    The old docstring read "the API resolves the tenant server-side; a worker's tenant claim is
    not an input". That is the correct argument for the public plane, where `Remote-Tenant` is
    dropped, and the wrong one here: `OcrCallback.tenant_id` is a REQUIRED field and `_scoped`
    turns a tenant-less callback into a 404. Because the suite only ever compared `_body`'s
    output with itself, the adapter shipped a body the route rejects on twelve fields at once.
    """
    body = _body(_port_input())

    assert set(body) == {
        "tenant_id",
        "correlation_id",
        "run_id",
        "job_id",
        "caller_kind",
        "payload",
    }
    assert body["tenant_id"] == TENANT_A
    assert body["caller_kind"] == "service"
    # Nested, not flattened: the route's `payload` field is a model of its own.
    assert body["payload"] == {
        "status": "succeeded",
        "ir_object_ref": "ir/doc-1/ver-1.json",
        "page_count": 1,
    }


def test_the_report_body_omits_what_the_request_path_already_says() -> None:
    """`document_id` and `version_id` are in the URL; stating them twice invites a disagreement."""
    body = _body(_port_input())
    for stated_elsewhere in ("document_id", "version_id", "ocr_profile", "attempt"):
        assert stated_elsewhere not in body


def test_the_report_body_is_accepted_by_the_routes_own_model() -> None:
    """The contract check, against the real model rather than against this adapter's idea of it.

    `worker_ocr/ports.py`'s docstring names the route and `internal_v1.py` is the other half; the
    two agreeing is the proof, and nothing was checking it. The import is skipped rather than
    failed when `services/api` is not on the path, because this suite must stay runnable with
    only the worker installed.
    """
    internal_v1 = pytest.importorskip("app.internal_v1")

    model = internal_v1.OcrCallback.model_validate(_body(_port_input()))
    assert model.payload.status == "succeeded"
    assert model.tenant_id == TENANT_A


def _callback(responses: list[Any] | None = None) -> tuple[HttpOcrCallback, RecordingClient]:
    config = CallbackConfig.from_env({BASE_URL_ENV: "http://api:8000"})
    assert config is not None
    client = RecordingClient(responses)
    return HttpOcrCallback(config, client), client


def test_an_identifier_that_is_not_an_identifier_never_reaches_the_url() -> None:
    """Refused rather than escaped, and the rejected value is never echoed."""
    callback, _ = _callback()
    with pytest.raises(CallbackRefusedError):
        callback.report({"document_id": "../../admin", "version_id": "ver-1"})
    with pytest.raises(CallbackRefusedError):
        callback.report({"document_id": "doc-1", "version_id": None})


def test_the_callback_targets_the_internal_versioned_path() -> None:
    """`PATCH /internal/v1/documents/{id}/versions/{version_id}/ocr`, and nothing else."""
    callback, client = _callback()
    callback.report({"document_id": "doc-1", "version_id": "ver-1", "payload": {"status": "ready"}})
    call = client.calls[0]
    assert call["method"] == "PATCH"
    assert call["url"] == "http://api:8000/internal/v1/documents/doc-1/versions/ver-1/ocr"
    assert call["headers"]["remote-service"] == "worker-ocr"


def test_the_correlation_id_survives_the_worker_hop() -> None:
    """The edge seeds X-Request-Id; the worker forwards the same id on its own call."""
    callback, client = _callback()
    callback.report(
        {"document_id": "doc-1", "version_id": "ver-1", "correlation_id": "corr-0000001"}
    )
    assert client.calls[0]["headers"]["x-request-id"] == "corr-0000001"


def test_a_credential_in_the_configured_url_is_refused() -> None:
    """A credential in a URL ends up in every log of every client library."""
    with pytest.raises(CallbackRefusedError):
        CallbackConfig.from_env({BASE_URL_ENV: "https://user:pass@api:8000"})


def test_the_instance_metadata_address_is_refused() -> None:
    """An operator typo must not point the unit that reads raw documents at a credential."""
    with pytest.raises(CallbackRefusedError):
        CallbackConfig.from_env({BASE_URL_ENV: "http://169.254.169.254"})


def test_a_non_http_scheme_is_refused() -> None:
    """The callback speaks HTTP to one internal service and nothing else."""
    with pytest.raises(CallbackRefusedError):
        CallbackConfig.from_env({BASE_URL_ENV: "file:///etc/passwd"})


def test_an_unconfigured_callback_is_absent_rather_than_silently_skipped() -> None:
    """A worker that reports nothing leaves every document stuck in its previous state."""
    assert CallbackConfig.from_env({}) is None


def test_a_4xx_is_not_retried_but_a_5xx_is() -> None:
    """Replaying a contract disagreement only replays the bug."""
    payload: dict[str, Any] = {"document_id": "doc-1", "version_id": "ver-1", "payload": {}}
    callback, refusing = _callback([FakeResponse(422)])
    with pytest.raises(CallbackRefusedError):
        callback.report(payload)
    assert len(refusing.calls) == 1

    callback, failing = _callback([FakeResponse(503), FakeResponse(503)])
    with pytest.raises(CallbackUnavailableError):
        callback.report(payload)
    assert len(failing.calls) == 2


# --------------------------------------------------------------------------------- broker


def test_a_prefetch_above_one_is_a_startup_error_not_a_warning() -> None:
    """Concurrency 1 is a capacity contract, enforced at the transport as well as in the loop."""
    with pytest.raises(WorkerConfigError) as caught:
        AmqpConfig.from_env({URL_ENV: "amqp://rabbit", PREFETCH_ENV: "4"})
    assert caught.value.details["prefetch"] == 4


def test_an_unparsable_prefetch_is_refused_by_name() -> None:
    """The offending value is never echoed, only the variable's name."""
    with pytest.raises(WorkerConfigError) as caught:
        AmqpConfig.from_env({URL_ENV: "amqp://rabbit", PREFETCH_ENV: "many"})
    assert caught.value.details["env_var"] == PREFETCH_ENV


def test_an_unconfigured_broker_is_absent() -> None:
    """There is no in-memory fallback queue to quietly consume from."""
    assert AmqpConfig.from_env({}) is None

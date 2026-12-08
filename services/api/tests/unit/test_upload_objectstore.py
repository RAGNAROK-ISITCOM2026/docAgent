"""The deposit's write boundary: tenant prefixing, fail-closed refusal, and log hygiene.

Every test here exists because the absence of this module's subject was a live defect: the API
recorded a document row and published an OCR job while the object gateway held no buckets at
all, so each job failed reading a key that was never written. These assertions pin the three
things that must stay true now that it does write — the key is tenant-prefixed, a failure
refuses instead of degrading, and a 403 is reported as an environment fault without naming a
credential.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any

import pytest
from docagent_shared.objectstore import S3Config

from app.documents.objectstore import (
    META_SENSITIVITY,
    S3QuarantineWriter,
    _tenant_key,
    store_original_or_refuse,
)
from app.errors import StorageUnavailable, error_envelope

TENANT_A = "00000000-0000-4000-8000-0000000000a1"
TENANT_B = "00000000-0000-4000-8000-0000000000b2"
PDF = b"%PDF-1.7 fixture bytes"

_CONFIG = S3Config(
    endpoint="http://gateway.invalid:7070",
    quarantine_bucket="q-bucket",
    documents_bucket="d-bucket",
    access_key_id="test-access-key-id",
    # An inert placeholder, never a real credential. Asserted below to stay out of every log.
    secret_access_key="test-secret-value-not-a-real-key",
    region="local",
)


class _Response:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self.content = b""
        self.text = ""


class _FakeClient:
    """Records the request instead of making it, and answers with a scripted status."""

    def __init__(self, statuses: list[int] | None = None) -> None:
        self._statuses = statuses or [200]
        self.calls: list[dict[str, Any]] = []

    async def request(
        self, method: str, url: str, *, headers: dict[str, str], content: bytes | None
    ) -> _Response:
        self.calls.append({"method": method, "url": url, "headers": headers, "content": content})
        status = self._statuses[min(len(self.calls) - 1, len(self._statuses) - 1)]
        return _Response(status)

    async def aclose(self) -> None:
        return None


def _writer(statuses: list[int] | None = None) -> tuple[S3QuarantineWriter, _FakeClient]:
    client = _FakeClient(statuses)
    return S3QuarantineWriter(_CONFIG, client=client), client


def _store(writer: S3QuarantineWriter, ref: str | None = None) -> str:
    return asyncio.run(
        writer.store_original(
            ref or f"{TENANT_A}/doc-1/v-1",
            PDF,
            tenant_id=TENANT_A,
            media_type="application/pdf",
            sensitivity="sensitive",
        )
    )


# ------------------------------------------------------------------ the key is tenant-prefixed


def test_a_ref_without_the_tenant_is_prefixed_with_it() -> None:
    assert _tenant_key("doc-1/v-1", TENANT_A) == f"{TENANT_A}/doc-1/v-1"


def test_a_ref_that_already_carries_its_own_tenant_is_used_as_given() -> None:
    ref = f"{TENANT_A}/doc-1/v-1"
    assert _tenant_key(ref, TENANT_A) == ref


def test_a_ref_naming_another_tenant_becomes_a_key_that_cannot_exist() -> None:
    """The inter-tenant case: B's path under A's prefix addresses nothing, it does not reach B."""
    key = _tenant_key(f"{TENANT_B}/doc-1/v-1", TENANT_A)
    assert key == f"{TENANT_A}/{TENANT_B}/doc-1/v-1"
    assert not key.startswith(TENANT_B)


@pytest.mark.parametrize(
    "ref",
    [
        "../other-tenant/doc-1",
        "doc-1/../../etc/passwd",
        "./doc-1",
        "doc-1//v-1",
        "",
        "https://evil.example/object",
        "doc-1/v\x00-1",
        "doc-1/v\x7f-1",
    ],
)
def test_a_ref_that_could_escape_the_prefix_is_refused(ref: str) -> None:
    with pytest.raises(StorageUnavailable):
        _tenant_key(ref, TENANT_A)


def test_an_absent_tenant_is_refused_rather_than_defaulted() -> None:
    with pytest.raises(StorageUnavailable):
        _tenant_key("doc-1/v-1", "")


# --------------------------------------------------------------------------- the write succeeds


def test_the_deposit_is_put_under_the_tenant_prefix_with_the_checked_facts() -> None:
    writer, client = _writer()
    digest = _store(writer)
    assert digest == f"sha256:{hashlib.sha256(PDF).hexdigest()}"
    call = client.calls[0]
    assert call["method"] == "PUT"
    # The quarantine bucket, and the tenant prefix inside it.
    assert f"/q-bucket/{TENANT_A}/doc-1/v-1" in call["url"]
    assert call["content"] == PDF
    assert call["headers"]["content-type"] == "application/pdf"
    assert call["headers"][META_SENSITIVITY] == "sensitive"
    # The integrity header the gateway checks is the same number the caller records.
    assert call["headers"]["x-amz-content-sha256"] == hashlib.sha256(PDF).hexdigest()


def test_the_declared_extension_is_not_sent_because_no_one_declared_one() -> None:
    """An extension derived from the media type the API already checked is not a second check."""
    writer, client = _writer()
    _store(writer)
    assert "x-amz-meta-declared-extension" not in client.calls[0]["headers"]


def test_the_write_is_signed_for_the_configured_region() -> None:
    """The region is scoped into the credential, and a mismatch refuses every call."""
    writer, client = _writer()
    _store(writer)
    assert "/local/s3/aws4_request" in client.calls[0]["headers"]["Authorization"]


# ------------------------------------------------------------------------------- fail closed


def test_no_configured_writer_refuses_the_upload_rather_than_skipping_the_write() -> None:
    with pytest.raises(StorageUnavailable):
        asyncio.run(
            store_original_or_refuse(
                None,
                object_ref=f"{TENANT_A}/doc-1/v-1",
                data=PDF,
                tenant_id=TENANT_A,
                media_type="application/pdf",
                sensitivity="sensitive",
            )
        )


def test_an_object_that_cannot_store_is_refused_rather_than_trusted() -> None:
    """A writer-shaped object with no `store_original` is still a refusal, not a silent pass."""
    with pytest.raises(StorageUnavailable):
        asyncio.run(
            store_original_or_refuse(
                object(),
                object_ref=f"{TENANT_A}/doc-1/v-1",
                data=PDF,
                tenant_id=TENANT_A,
                media_type="application/pdf",
                sensitivity="sensitive",
            )
        )


@pytest.mark.parametrize("status", [403, 404, 500, 503])
def test_every_gateway_refusal_raises_rather_than_returning_a_digest(status: int) -> None:
    writer, _ = _writer([status])
    with pytest.raises(StorageUnavailable):
        _store(writer)


def test_an_unreachable_gateway_is_a_refusal_and_quotes_no_url() -> None:
    class _Dead:
        async def request(self, *args: Any, **kwargs: Any) -> _Response:
            raise OSError(f"connect to http://gateway.invalid:7070/q-bucket/{TENANT_A} failed")

    writer = S3QuarantineWriter(_CONFIG, client=_Dead())
    with pytest.raises(StorageUnavailable) as caught:
        _store(writer)
    message = str(caught.value)
    # The transport error quoted the tenant and the bucket; the error that escapes must not.
    assert TENANT_A not in message
    assert "gateway.invalid" not in message
    assert "q-bucket" not in message


# -------------------------------------------------------------------------------- log hygiene


def test_a_403_is_logged_as_an_environment_fault_naming_variables_not_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    writer, _ = _writer([403])
    with caplog.at_level(logging.ERROR), pytest.raises(StorageUnavailable):
        _store(writer)
    emitted = " ".join(record.getMessage() for record in caplog.records)
    assert "document.upload.storage_refused" in emitted
    # The variable NAMES are the actionable part and are expected.
    assert "S3_REGION" in emitted
    # Neither credential value, nor the key, nor the document bytes.
    assert _CONFIG.secret_access_key not in emitted
    assert _CONFIG.access_key_id not in emitted
    assert TENANT_A not in emitted
    assert "PDF-1.7" not in emitted


def test_the_error_envelope_reports_a_retryable_contract_code() -> None:
    envelope = error_envelope(
        StorageUnavailable("object storage refused the write"), correlation_id="abcdef0123456789"
    )
    assert envelope["code"] == "storage_unavailable"
    assert envelope["retryable"] is True
    # The client-safe message is written in the repository, so it quotes nothing submitted.
    assert "q-bucket" not in envelope["message"]


# ------------------------------------------------------------------------------ provisioning


def test_a_bucket_that_already_exists_is_not_recreated() -> None:
    writer, client = _writer([200])
    assert asyncio.run(writer.ensure_bucket("q-bucket")) is False
    assert [call["method"] for call in client.calls] == ["HEAD"]


def test_a_missing_bucket_is_created_once() -> None:
    writer, client = _writer([404, 200])
    assert asyncio.run(writer.ensure_bucket("q-bucket")) is True
    assert [call["method"] for call in client.calls] == ["HEAD", "PUT"]


# --------------------------------------------------------------- reading an original back


class _BodyClient(_FakeClient):
    """Streams a fixed body in chunks, so the read side's checks run on real bytes and the test
    can see how many chunks were pulled before the read was abandoned."""

    def __init__(self, body: bytes, *, status: int = 200, chunk: int = 4) -> None:
        super().__init__([status])
        self._body = body
        self._status = status
        self._chunk = chunk
        self.chunks_served = 0

    def stream(self, method: str, url: str, *, headers: dict[str, str]) -> Any:
        self.calls.append({"method": method, "url": url, "headers": headers, "content": None})
        client = self

        class _Stream:
            status_code = client._status

            async def __aenter__(self) -> Any:
                return self

            async def __aexit__(self, *exc: object) -> None:
                return None

            async def aiter_bytes(self) -> Any:
                for start in range(0, len(client._body), client._chunk):
                    client.chunks_served += 1
                    yield client._body[start : start + client._chunk]

        return _Stream()


def _read_original(body: bytes, *, expected: str, max_bytes: int = 1024) -> tuple[bytes, Any]:
    client = _BodyClient(body)
    writer = S3QuarantineWriter(_CONFIG, client=client)
    got = asyncio.run(
        writer.read_original(
            "doc-1/v-1", tenant_id=TENANT_A, expected_sha256=expected, max_bytes=max_bytes
        )
    )
    return got, client


def test_an_original_is_read_from_the_quarantine_bucket_under_the_tenant_prefix() -> None:
    body, client = _read_original(PDF, expected="sha256:" + hashlib.sha256(PDF).hexdigest())
    assert body == PDF
    assert client.calls[0]["method"] == "GET"
    assert client.calls[0]["url"].endswith(f"/q-bucket/{TENANT_A}/doc-1/v-1")


def test_an_original_that_fails_its_digest_is_refused_not_served() -> None:
    with pytest.raises(StorageUnavailable):
        _read_original(PDF, expected="sha256:" + "0" * 64)


def test_an_oversized_original_is_a_verdict_not_a_storage_fault() -> None:
    from app.errors import PayloadTooLarge

    with pytest.raises(PayloadTooLarge):
        _read_original(PDF, expected="sha256:" + hashlib.sha256(PDF).hexdigest(), max_bytes=4)


def test_an_oversized_original_is_abandoned_mid_stream_not_loaded_whole() -> None:
    from app.errors import PayloadTooLarge

    client = _BodyClient(b"%PDF-" + b"0" * 4000, chunk=10)
    writer = S3QuarantineWriter(_CONFIG, client=client)
    with pytest.raises(PayloadTooLarge):
        asyncio.run(
            writer.read_original(
                "doc-1/v-1", tenant_id=TENANT_A, expected_sha256="sha256:" + "0" * 64, max_bytes=50
            )
        )
    assert client.chunks_served <= 6  # stopped just past 50 bytes, not after 4 KB


def test_a_refused_original_read_is_storage_unavailable() -> None:
    writer = S3QuarantineWriter(_CONFIG, client=_BodyClient(b"", status=404))
    with pytest.raises(StorageUnavailable):
        asyncio.run(
            writer.read_original(
                "doc-1/v-1", tenant_id=TENANT_A, expected_sha256="sha256:" + "0" * 64, max_bytes=50
            )
        )

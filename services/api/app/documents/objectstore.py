"""The deposit's write boundary: the uploaded bytes into the quarantine bucket.

Until this module existed, the upload route validated the file, scanned it, ran the quarantine
gate, recorded a document row and published an OCR job — and never wrote the bytes anywhere. The
gateway held no buckets at all. So every deposit produced a job whose `object_ref` pointed at
nothing, and `worker-ocr` reported `storage_key_refused` on each one: a verdict that reads like a
statement about the document and was a statement about the API's missing write.

Two rules follow from that, and they are the whole module:

* **No bytes, no document.** `store_original_or_refuse` raises, the route refuses with
  `storage_unavailable` and nothing is recorded. A row whose object was never written is worse
  than a refused upload, because the row claims a state and everything downstream trusts it.
* **The absence of a configured writer is itself a failure**, exactly as `antivirus.scan_upload`
  treats a missing scanner. There is no "stored it somewhere else" path to find here.

The bytes land in the **quarantine** bucket under the same logical `object_ref` the OCR job
carries, which is the key `worker-ocr` already HEADs and GETs. Content-Type and the
`x-amz-meta-*` header are set because the worker re-validates against them: it sniffs the magic
bytes itself and rejects a mismatch, so writing the type the API checked is what lets the second
check mean something rather than just trusting the first.

`httpx` is imported inside the functions that use it, not at module scope, so
`app.factory.create_app()` builds and the domain suite runs with the `adapters` extra
uninstalled — the same discipline the asyncpg, aio-pika and redis adapters follow.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Protocol

from docagent_shared.objectstore import (
    ACCESS_KEY_ENV,
    EMPTY_SHA256,
    REGION_ENV,
    SECRET_KEY_ENV,
    S3Config,
    sigv4_headers,
    uri_encode,
)

from ..core.logging import StructuredLogger
from ..errors import PayloadTooLarge, StorageUnavailable

_log = StructuredLogger()

# The names `worker_ocr.objectstore` reads back off the object. Spelled out in both places on
# purpose: they are a wire contract between two deployment units, and hiding them behind a shared
# constant would hide that a change here changes what the worker sees.
META_EXTENSION = "x-amz-meta-declared-extension"
META_SENSITIVITY = "x-amz-meta-sensitivity"

#: Cap on a Document IR read into API memory. A 300-page IR of text blocks is well under
#: this; the cap exists so a wrong key cannot pull an arbitrary object into a 1280m process.
MAX_IR_BYTES = 32 * 1024 * 1024


class QuarantineWriter(Protocol):
    """The port the upload route depends on. Keeps httpx out of the route's type signature."""

    async def store_original(
        self,
        object_ref: str,
        data: bytes,
        *,
        tenant_id: str,
        media_type: str,
        sensitivity: str,
    ) -> str:
        """Write the bytes; return the `sha256:<hex>` digest of exactly what was written."""
        ...


class S3QuarantineWriter:
    """`QuarantineWriter` against VersityGW, path-style, signed with SigV4.

    Holds the API's storage identity: it WRITES the deposit into the quarantine bucket and
    READS the Document IR back out of the documents bucket. It reads the original bytes back in
    exactly one place, `read_original`, for the export path's `original` theme
    (`internal_export_source.py`): the export worker holds no storage credential by design, so the
    API reads the upload as the requester and serves it, after its own ACL checks.
    """

    def __init__(self, config: S3Config, client: Any | None = None) -> None:
        self._config = config
        self._client = client if client is not None else self._build_client(config)

    @staticmethod
    def _build_client(config: S3Config) -> Any:
        import httpx

        # Redirects are not followed: a redirect would re-point a signed request at a host the
        # signature was not computed for.
        return httpx.AsyncClient(
            timeout=httpx.Timeout(config.timeout_seconds),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
        )

    async def aclose(self) -> None:
        close = getattr(self._client, "aclose", None)
        if close is not None:
            await close()

    async def store_original(
        self,
        object_ref: str,
        data: bytes,
        *,
        tenant_id: str,
        media_type: str,
        sensitivity: str,
    ) -> str:
        """PUT the deposit into quarantine under `{tenant_id}/...`, tenant-prefixed always.

        The digest is computed over the exact bytes sent, and SigV4 needs it anyway for
        `x-amz-content-sha256`, so the integrity header the gateway checks and the digest the
        caller records are the same number over the same bytes.

        The declared extension is deliberately **not** sent. The API never carries the filename
        the browser supplied, so the only extension available would be one derived from the media
        type the API already checked — a tautology dressed as a second check. `worker-ocr`'s
        `extension_agrees` treats an absent extension as "not a mismatch", which is the honest
        reading: nobody declared one.
        """
        key = _tenant_key(object_ref, tenant_id)
        digest = hashlib.sha256(data).hexdigest()
        await self._request(
            "PUT",
            self._config.quarantine_bucket,
            key,
            body=data,
            payload_sha256=digest,
            extra_headers={"content-type": media_type, META_SENSITIVITY: sensitivity},
        )
        return f"sha256:{digest}"

    async def read_document_json(
        self,
        object_ref: str,
        *,
        tenant_id: str,
        expected_sha256: str | None = None,
        max_bytes: int = MAX_IR_BYTES,
    ) -> dict[str, Any]:
        """Read one JSON object out of the **documents** bucket, tenant-prefixed and verified.

        This is the read half of the deposit's round trip: `worker-ocr` writes the Document IR
        here, and the reader route needs it back to show a document's extracted text.

        `expected_sha256` is checked against the bytes actually received, not assumed. The digest
        is the one `record_ocr` stored next to the key, so a mismatch means the object at that
        key is not the object the worker hashed — a swapped or truncated payload — and the only
        safe answer is to refuse. Verifying costs one hash over a payload already in memory.

        The size cap is the second gate, applied to the body rather than to a declared length: a
        gateway's `content-length` is the gateway's claim, and this process has 1280m.
        """
        key = _tenant_key(object_ref, tenant_id)
        response = await self._request("GET", self._config.documents_bucket, key)
        body: bytes = response.content
        if len(body) > max_bytes:
            _log.error("document.text.oversize", byte_count=len(body))
            raise StorageUnavailable("stored document payload exceeds the read cap")
        if expected_sha256:
            seen = f"sha256:{hashlib.sha256(body).hexdigest()}"
            if seen != expected_sha256:
                # Never log either digest: both are derived from document bytes.
                _log.error("document.text.digest_mismatch", byte_count=len(body))
                raise StorageUnavailable("stored document payload failed its integrity check")
        try:
            parsed = json.loads(body)
        except ValueError:
            raise StorageUnavailable("stored document payload is not readable") from None
        if not isinstance(parsed, dict):
            raise StorageUnavailable("stored document payload is not an object")
        return parsed

    async def read_original(
        self,
        object_ref: str,
        *,
        tenant_id: str,
        expected_sha256: str,
        max_bytes: int,
    ) -> bytes:
        """Read one uploaded original out of the **quarantine** bucket, tenant-prefixed and verified.

        The deposit is written there (`store_original`) and stays there: `worker-ocr` reads it from
        the same key. `expected_sha256` is the version's recorded content hash and is mandatory:
        a body that does not hash to it is not the version the citations name, so it is refused
        (closed) rather than served. The body is STREAMED and the read is abandoned as soon as it
        passes `max_bytes`, so an oversized or wrong object never lands in API memory whole; an
        oversized body is `PayloadTooLarge`, a verdict, not a retryable storage fault.
        """
        key = _tenant_key(object_ref, tenant_id)
        body = await self._stream_get(self._config.quarantine_bucket, key, max_bytes=max_bytes)
        if f"sha256:{hashlib.sha256(body).hexdigest()}" != expected_sha256:
            # Never log either digest: both are derived from document bytes.
            _log.error("document.original.digest_mismatch", byte_count=len(body))
            raise StorageUnavailable("stored original failed its integrity check")
        return body

    async def ensure_bucket(self, bucket: str) -> bool:
        """Create `bucket` if the gateway does not already hold it. True when it was created.

        Idempotent, and separate from the write path on purpose: provisioning is an operator
        action (`scripts/storage-provision.sh`), not something a request does. A route that
        created its own bucket on a 404 would turn a mistyped bucket name into a new, empty,
        apparently-working bucket.
        """
        head = await self._request("HEAD", bucket, "", allow_status=(404,))
        if int(head.status_code) != 404:
            return False
        await self._request("PUT", bucket, "")
        return True

    def _signed(
        self,
        method: str,
        bucket: str,
        key: str,
        *,
        payload_sha256: str,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[str, dict[str, str]]:
        import httpx

        path = f"/{bucket}/{key}" if key else f"/{bucket}"
        url = f"{self._config.endpoint}{uri_encode(path, encode_slash=False)}"
        host = httpx.URL(self._config.endpoint).netloc.decode("ascii")
        headers = sigv4_headers(
            config=self._config,
            method=method,
            host=host,
            path=path,
            payload_sha256=payload_sha256,
            extra_headers=extra_headers,
        )
        return url, headers

    async def _stream_get(self, bucket: str, key: str, *, max_bytes: int) -> bytes:
        """GET with the body read in chunks; abandoned (connection closed) past `max_bytes`."""
        url, headers = self._signed("GET", bucket, key, payload_sha256=EMPTY_SHA256)
        received = bytearray()
        try:
            async with self._client.stream("GET", url, headers=headers) as response:
                status = int(response.status_code)
                if status >= 400:
                    # The body is an S3 error document naming the key: never read.
                    _log.error("document.upload.storage_refused", status_code=status)
                    raise StorageUnavailable("object storage refused the read")
                async for chunk in response.aiter_bytes():
                    received.extend(chunk)
                    if len(received) > max_bytes:
                        _log.warn("document.original.oversize", byte_count=len(received))
                        raise PayloadTooLarge("stored original exceeds the read cap")
        except (StorageUnavailable, PayloadTooLarge):
            raise
        except Exception:  # noqa: BLE001 - transport errors quote the URL (tenant, document ids).
            raise StorageUnavailable("object storage is unreachable") from None
        return bytes(received)

    async def _request(
        self,
        method: str,
        bucket: str,
        key: str,
        *,
        body: bytes | None = None,
        payload_sha256: str | None = None,
        extra_headers: dict[str, str] | None = None,
        allow_status: tuple[int, ...] = (),
    ) -> Any:
        import httpx

        path = f"/{bucket}/{key}" if key else f"/{bucket}"
        url = f"{self._config.endpoint}{uri_encode(path, encode_slash=False)}"
        host = httpx.URL(self._config.endpoint).netloc.decode("ascii")
        if payload_sha256 is None:
            payload_sha256 = hashlib.sha256(body).hexdigest() if body else EMPTY_SHA256
        headers = sigv4_headers(
            config=self._config,
            method=method,
            host=host,
            path=path,
            payload_sha256=payload_sha256,
            extra_headers=extra_headers,
        )
        try:
            response = await self._client.request(method, url, headers=headers, content=body)
        except Exception:  # noqa: BLE001 - httpx transport errors quote the URL, which carries
            # the tenant and document ids. Only the fact of failure crosses this boundary.
            raise StorageUnavailable("object storage is unreachable") from None
        status = int(response.status_code)
        if status in allow_status:
            return response
        if status >= 400:
            # A 403 is this deployment's credential or region, not the document's fault. The
            # client sees one retryable code either way; the operator gets the variable NAMES.
            if status == 403:
                _log.error(
                    "document.upload.storage_refused",
                    status_code=status,
                    env_var=[ACCESS_KEY_ENV, SECRET_KEY_ENV, REGION_ENV],
                )
            else:
                _log.error("document.upload.storage_refused", status_code=status)
            # The response body is an S3 error document naming the key: never read into the error.
            raise StorageUnavailable("object storage refused the write")
        return response


def _tenant_key(object_ref: str, tenant_id: str) -> str:
    """The physical key, always under `{tenant_id}/`.

    `versions.object_key` already built this ref from the request's own tenant, so this is the
    second check rather than the first — and it is the one that holds if a caller ever supplies
    the ref. A ref naming another tenant becomes `<tenant>/<other-tenant>/...`: a key that does
    not exist, rather than a key that belongs to someone else.
    """
    if not object_ref or not tenant_id:
        raise StorageUnavailable("object_ref and tenant_id are both required")
    if "://" in object_ref:
        raise StorageUnavailable("object_ref must be a storage key, not a URL")
    parts = object_ref.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise StorageUnavailable("object_ref must not contain an empty or relative segment")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in object_ref):
        raise StorageUnavailable("object_ref must not contain control characters")
    if parts[0] == tenant_id:
        return object_ref
    return f"{tenant_id}/{object_ref}"


async def store_original_or_refuse(
    writer: object | None,
    *,
    object_ref: str,
    data: bytes,
    tenant_id: str,
    media_type: str,
    sensitivity: str,
) -> str:
    """Store the deposit, or refuse the upload. There is no third outcome.

    `writer is None` means this deployment has no storage grant, and that is a refusal rather
    than a skip — the same shape as `antivirus.scan_upload`, for the same reason: a route that
    continues past a missing dependency records a document the platform cannot honour.
    """
    store = getattr(writer, "store_original", None) if writer is not None else None
    if not callable(store):
        _log.error("document.upload.storage_not_configured")
        raise StorageUnavailable("object storage is not configured")
    digest: str = await store(
        object_ref,
        data,
        tenant_id=tenant_id,
        media_type=media_type,
        sensitivity=sensitivity,
    )
    return digest


__all__ = [
    "META_EXTENSION",
    "META_SENSITIVITY",
    "QuarantineWriter",
    "S3QuarantineWriter",
    "store_original_or_refuse",
]

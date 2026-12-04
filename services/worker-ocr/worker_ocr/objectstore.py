"""`ObjectStorePort` over VersityGW's S3 API, signed with SigV4 over httpx.

**Every physical key is tenant-prefixed, unconditionally.** The port's methods all take a
`tenant_id`, and this adapter is what makes that more than documentation: the key sent to the
gateway always begins with `<tenant_id>/`, so a job whose `object_ref` named another tenant's
path addresses an object that does not exist. No branch lets a caller's ref decide the prefix.

Reads go to the quarantine bucket, writes to the documents bucket — the worker-ocr storage
identity holds exactly those two grants and no general storage credential.

SigV4 is hand-rolled rather than pulled in with an SDK: the signing is ~40 lines of hmac, and an
SDK would hold megabytes of service metadata in the RSS of a 1536m container for three operations
(vps-budget: measure before adding a dependency that holds memory). It lives in
`docagent_shared.objectstore` rather than here because the API signs against the same gateway to
deposit the bytes this worker reads back, and a second copy of the signing drifts — the region is
the worked example, since it is scoped into the signature and a mismatch refuses *every* request.
The names it owns are re-exported below, so this module stays this worker's single storage import.

The credential is read once into the configuration and never logged, never placed in a URL, never
in an error.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from docagent_shared.ids import TenantId
from docagent_shared.objectstore import (
    ACCESS_KEY_ENV,
    DEFAULT_REGION,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTS_BUCKET_ENV,
    EMPTY_SHA256,
    ENDPOINT_ENV,
    QUARANTINE_BUCKET_ENV,
    REGION_ENV,
    REQUIRED_ENV,
    SECRET_KEY_ENV,
    TIMEOUT_ENV,
    S3Config,
    missing_storage_env,
    sigv4_headers,
    uri_encode,
)

from .errors import OcrWorkerError
from .ports import ObjectHead, StoredObject

# Metadata the API records on the quarantine object. An absent value is never guessed: an absent
# sensitivity resolves to Sensitive in `validation`, which is the fail-closed side.
_META_EXTENSION = "x-amz-meta-declared-extension"
_META_SENSITIVITY = "x-amz-meta-sensitivity"


class StorageUnavailableError(OcrWorkerError):
    # In `worker.RETRYABLE_ERROR_CODES`: a gateway blip is worth another attempt, unlike a
    # verdict about the document.
    code = "storage_unavailable"


class StorageAccessDeniedError(OcrWorkerError):
    """The gateway authorised nothing: 403.

    Separate from `StorageKeyRefusedError` because a 403 is a fact about *this deployment*, not
    about the document. Both used to map to `storage_key_refused`, and the consequence was
    concrete: `S3_REGION` was unset, so every request was signed for `us-east-1` against a
    gateway configured for `local`; the gateway answered `SignatureDoesNotMatch` with a 403; and
    each job was reported as a key refusal — a non-retryable verdict — and dropped. A one-line
    configuration fault presented as a verdict about the deposit.

    Retryable on purpose, and not because a retry fixes a signature: the credential or the region
    is corrected by an operator, and the alternative is discarding the job in the meantime. The
    DLQ and `RABBITMQ_MAX_QUEUE_LENGTH` bound the retry; losing the document is unbounded.
    """

    code = "storage_access_denied"


class StorageKeyRefusedError(OcrWorkerError):
    code = "storage_key_refused"


def tenant_key(object_ref: str, tenant_id: str) -> str:
    """The physical key for `object_ref` under `tenant_id`. Always tenant-prefixed.

    The documented layout is `{tenant_id}/quarantine/{upload_id}`
    (`services/api/app/documents/README.md` section 3), so a ref that already starts with the
    caller's own tenant is used as given and anything else is prefixed. A ref naming another
    tenant therefore becomes `<tenant_id>/<other-tenant>/...` — a key that does not exist, and
    is refused by the gateway rather than served.
    """
    if not object_ref or not tenant_id:
        raise StorageKeyRefusedError("object_ref and tenant_id are both required")
    if "://" in object_ref:
        raise StorageKeyRefusedError("object_ref must be a storage key, not a URL")
    parts = object_ref.split("/")
    if any(part in ("", ".", "..") for part in parts):
        # `..` would climb out of the tenant prefix, which is the one thing the prefix is for.
        raise StorageKeyRefusedError("object_ref must not contain an empty or relative segment")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in object_ref):
        raise StorageKeyRefusedError("object_ref must not contain control characters")
    if parts[0] == tenant_id:
        return object_ref
    return f"{tenant_id}/{object_ref}"


class S3ObjectStore:
    """`ObjectStorePort` against VersityGW, path-style: the gateway is a single host."""

    def __init__(self, config: S3Config, client: Any | None = None) -> None:
        self._config = config
        self._client = client if client is not None else self._build_client(config)

    @staticmethod
    def _build_client(config: S3Config) -> Any:
        import httpx

        # Redirects are not followed: a redirect would re-point a signed request at a host the
        # signature was not computed for, and this worker's egress is closed to everything but
        # the gateway, the broker and the internal API.
        return httpx.Client(
            timeout=httpx.Timeout(config.timeout_seconds),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=2, max_keepalive_connections=1),
        )

    def close(self) -> None:
        close = getattr(self._client, "close", None)
        if callable(close):
            close()

    def head(self, object_ref: str, *, tenant_id: TenantId) -> ObjectHead:
        key = tenant_key(object_ref, str(tenant_id))
        response = self._request("HEAD", self._config.quarantine_bucket, key)
        headers = {name.lower(): value for name, value in response.headers.items()}
        try:
            size_bytes = int(headers.get("content-length", "0"))
        except ValueError:
            size_bytes = 0
        return ObjectHead(
            object_ref=object_ref,
            size_bytes=max(size_bytes, 0),
            declared_media_type=(headers.get("content-type") or "").split(";")[0].strip() or None,
            declared_extension=headers.get(_META_EXTENSION) or None,
            etag=headers.get("etag"),
            # Absent is not "public": `Sensitivity.resolve(None)` yields Sensitive.
            sensitivity=headers.get(_META_SENSITIVITY) or None,
        )

    def fetch(self, object_ref: str, *, tenant_id: TenantId, max_bytes: int) -> bytes:
        """Download into the worker's own memory, refusing anything over the cap.

        `head` already refused an oversize object on its declared length; this is the second
        gate, because the declared length is the gateway's claim and the cap is ours.
        """
        key = tenant_key(object_ref, str(tenant_id))
        response = self._request("GET", self._config.quarantine_bucket, key)
        body: bytes = response.content
        if len(body) > max_bytes:
            raise StorageKeyRefusedError(
                "object exceeds the per-file byte cap", size_bytes=len(body)
            )
        return body

    def put_json(
        self, object_ref: str, payload: Mapping[str, object], *, tenant_id: TenantId
    ) -> StoredObject:
        """Write one JSON object; return the **logical** ref and the digest of the written body.

        The logical ref is what PostgreSQL stores; the tenant prefix is this adapter's business
        and stays here, so a stored ref can never be replayed against another tenant's prefix.

        The digest covers `body` — the exact bytes PUT — and is computed here because this is the
        only place those bytes exist. SigV4 already needs it for `x-amz-content-sha256`, so
        reporting it costs nothing and makes the gateway's integrity header and the database's
        `ir_sha256` the same number over the same bytes. Hashing a later re-serialisation of the
        IR would attest to a reconstruction, not to the stored object.
        """
        key = tenant_key(object_ref, str(tenant_id))
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        self._request(
            "PUT",
            self._config.documents_bucket,
            key,
            body=body,
            payload_sha256=digest,
            extra_headers={"content-type": "application/json"},
        )
        return StoredObject(object_ref=object_ref, sha256=f"sha256:{digest}")

    def _request(
        self,
        method: str,
        bucket: str,
        key: str,
        *,
        body: bytes | None = None,
        payload_sha256: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> Any:
        import httpx

        path = f"/{bucket}/{key}"
        url = f"{self._config.endpoint}{uri_encode(path, encode_slash=False)}"
        host = httpx.URL(self._config.endpoint).netloc.decode("ascii")
        # A caller that already hashed the body passes it rather than hashing twice; the value is
        # the same by construction, so the signature and the reported digest cannot diverge.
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
            response = self._client.request(method, url, headers=headers, content=body)
        except Exception:  # noqa: BLE001 - httpx raises a family of transport errors whose
            # messages quote the URL, which carries the tenant and document ids. Only the code
            # crosses this boundary.
            raise StorageUnavailableError("object storage is unreachable") from None
        status = int(response.status_code)
        if status >= 400:
            # The body is an S3 error document naming the key; it is never read into the error.
            # 403 and 404 are deliberately not the same verdict: 403 is a statement about this
            # deployment's credential or region, and 404 is the only one about the key itself.
            if status == 403:
                raise StorageAccessDeniedError(
                    "object storage refused to authorise the request",
                    status=status,
                    env_var=[ACCESS_KEY_ENV, SECRET_KEY_ENV, REGION_ENV],
                )
            failure = StorageKeyRefusedError if status == 404 else StorageUnavailableError
            raise failure("object storage refused the request", status=status)
        return response


__all__ = [
    "ACCESS_KEY_ENV",
    "DEFAULT_REGION",
    "DEFAULT_TIMEOUT_SECONDS",
    "DOCUMENTS_BUCKET_ENV",
    "ENDPOINT_ENV",
    "QUARANTINE_BUCKET_ENV",
    "REGION_ENV",
    "REQUIRED_ENV",
    "SECRET_KEY_ENV",
    "TIMEOUT_ENV",
    "S3Config",
    "S3ObjectStore",
    "StorageAccessDeniedError",
    "StorageKeyRefusedError",
    "StorageUnavailableError",
    "missing_storage_env",
    "sigv4_headers",
    "tenant_key",
]

"""`OcrCallbackPort`: the worker's report to the API's internal surface.

`PATCH /internal/v1/documents/{document_id}/versions/{version_id}/ocr`. PostgreSQL stays the
source of truth; this worker only reports what it produced. The body is identifiers, refs,
counts and codes — `PipelineResult.callback_payload` builds it, and there is no path by which
document text could enter it.

**`tenant_id` IS sent, and the previous paragraph here said the opposite.** The claim was that
the API resolves the tenant server-side from the document and that a worker naming one would be
a tenant claim the API must decide whether to trust. That is the right argument for the *public*
plane — it is why `Remote-Tenant` is in `DROPPED_HEADERS` — and it is the wrong argument here.
On this surface the tenant says only *which row to read*, from a caller already authenticated as
a named service on the worker network: `OcrCallback.tenant_id` is a required field, the route
puts the value in the WHERE clause, and `_scoped` answers 404 when the row is not that tenant's.
So it selects a scope, it does not grant one, and a callback naming no tenant is a 404 rather
than a query run unscoped. Acting on the old premise meant this worker's body was missing three
required fields and carrying nine forbidden ones; see `_body`.

The authenticated principal is still `Remote-Service`: a service, never a person.

The destination is operator-configured and internal, so the strict rules for tenant-supplied
endpoints do not apply to it. The instance-metadata address is refused anyway: an operator typo
must not be able to point the one unit that reads raw documents at a cloud credential endpoint.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Self
from urllib.parse import urlsplit

from .errors import OcrWorkerError

BASE_URL_ENV = "INTERNAL_API_BASE_URL"
SERVICE_ID_ENV = "INTERNAL_SERVICE_ID"
TIMEOUT_ENV = "INTERNAL_API_TIMEOUT_SECONDS"

DEFAULT_SERVICE_ID = "worker-ocr"
DEFAULT_TIMEOUT_SECONDS = 15.0
MAX_ATTEMPTS = 2

# ADR 0019: resource ids are opaque prefixed strings of exactly this shape. They are
# interpolated into a URL path, so the shape is checked rather than trusted.
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Link-local, including the cloud instance-metadata addresses.
_REFUSED_HOSTS = frozenset(
    {"169.254.169.254", "fd00:ec2::254", "metadata", "metadata.google.internal"}
)


class CallbackUnavailableError(OcrWorkerError):
    # The worker logs this and keeps the outcome: an unreachable API must not lose a job's
    # result, and the API can still reconcile from the IR object that was written.
    code = "callback_unavailable"


class CallbackRefusedError(OcrWorkerError):
    code = "callback_refused"


@dataclass(frozen=True, slots=True)
class CallbackConfig:
    base_url: str
    service_id: str = DEFAULT_SERVICE_ID
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self | None:
        """Build a configuration, or return None when the internal API is not configured."""
        environ = os.environ if env is None else env
        base_url = environ.get(BASE_URL_ENV, "").strip().rstrip("/")
        if not base_url:
            return None
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise CallbackRefusedError(
                "internal API URL is not an http(s) URL", env_var=BASE_URL_ENV
            )
        if parts.username or parts.password or parts.query:
            # A credential in a URL ends up in every log and every error of every client library.
            raise CallbackRefusedError(
                "internal API URL must carry no credentials and no query", env_var=BASE_URL_ENV
            )
        if parts.hostname.strip("[]").lower() in _REFUSED_HOSTS:
            raise CallbackRefusedError(
                "internal API URL names a metadata address", env_var=BASE_URL_ENV
            )
        raw_timeout = environ.get(TIMEOUT_ENV, "").strip()
        try:
            timeout = float(raw_timeout) if raw_timeout else DEFAULT_TIMEOUT_SECONDS
        except ValueError:
            timeout = DEFAULT_TIMEOUT_SECONDS
        return cls(
            base_url=base_url,
            service_id=environ.get(SERVICE_ID_ENV, "").strip() or DEFAULT_SERVICE_ID,
            timeout_seconds=timeout if timeout > 0 else DEFAULT_TIMEOUT_SECONDS,
        )

    def log_fields(self) -> dict[str, object]:
        """No host and no URL: the base URL is operator configuration, not an audit field."""
        return {"duration_seconds": self.timeout_seconds}


class HttpOcrCallback:
    """`OcrCallbackPort` over httpx. One PATCH, bounded retries, nothing buffered."""

    def __init__(self, config: CallbackConfig, client: Any | None = None) -> None:
        self._config = config
        self._client = client if client is not None else self._build_client(config)

    @staticmethod
    def _build_client(config: CallbackConfig) -> Any:
        import httpx

        # Redirects are not followed: a redirect is a different destination, and this worker's
        # egress is closed to everything but the storage gateway, the broker and this API.
        return httpx.Client(
            timeout=httpx.Timeout(config.timeout_seconds),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=2, max_keepalive_connections=1),
        )

    def close(self) -> None:
        close = getattr(self._client, "close", None)
        if callable(close):
            close()

    def report(self, payload: Mapping[str, object]) -> None:
        """Send one outcome. Raises on failure, so the worker logs it and keeps the result."""
        document_id = _identifier(payload.get("document_id"), "document_id")
        version_id = _identifier(payload.get("version_id"), "version_id")
        url = (
            f"{self._config.base_url}/internal/v1/documents/{document_id}/versions/{version_id}/ocr"
        )
        headers = {"content-type": "application/json", "remote-service": self._config.service_id}
        correlation_id = payload.get("correlation_id")
        if isinstance(correlation_id, str) and _ID_RE.match(correlation_id):
            # The edge seeds X-Request-Id and the API reads it from a trusted peer only. This is
            # how the correlation id survives the worker hop.
            headers["x-request-id"] = correlation_id
        self._patch(url, headers=headers, body=_body(payload))

    def _patch(self, url: str, *, headers: Mapping[str, str], body: Mapping[str, object]) -> None:
        reason = "unreachable"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._client.request("PATCH", url, headers=dict(headers), json=body)
            except Exception:  # noqa: BLE001 - httpx transport errors quote the URL, which
                # carries the document and version ids. Only the code crosses this boundary.
                reason = "unreachable"
            else:
                status = int(response.status_code)
                if 200 <= status < 300:
                    return
                if status < 500:
                    # A 4xx is a contract disagreement; replaying it only replays the bug.
                    raise CallbackRefusedError("internal API refused the report", status=status)
                reason = "server_error"
            if attempt < MAX_ATTEMPTS:
                time.sleep(0.5 * attempt)
        raise CallbackUnavailableError("internal API did not accept the report", reason_code=reason)


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        # Refused rather than escaped: an id that is not an id has no business in a URL path,
        # and the rejected value is never echoed.
        raise CallbackRefusedError("identifier is not of the expected shape", location=field)
    return value


# The route's envelope (`internal_v1._WorkerIdentity`). Exactly these five, and the pipeline's
# payload nested under `payload`.
ENVELOPE_FIELDS: tuple[str, ...] = (
    "tenant_id",
    "correlation_id",
    "run_id",
    "job_id",
    "caller_kind",
)


def _body(payload: Mapping[str, object]) -> dict[str, object]:
    """The report body: the route's envelope, with the pipeline's payload NESTED under it.

    This used to flatten `payload["payload"]` to the top level and forward three identifiers,
    which produced a body the route cannot parse at all. `OcrCallback` is
    `{tenant_id, correlation_id, run_id, job_id, caller_kind, payload}` with `extra="forbid"`, so
    the flattened shape failed on **twelve** fields at once — three required ones missing and
    nine forbidden ones present. The OCR worker could never have reported a result over HTTP;
    nothing caught it because the suite asserted this function's output against itself.

    The old docstring said `tenant_id` was "dropped on purpose — the API resolves the tenant
    server-side", and that premise was the defect. The API resolves *which row to read* from the
    tenant the caller names, `OcrCallback.tenant_id` is a required field, and `_scoped` turns a
    callback with no tenant into a 404 rather than running a query unscoped. Naming the tenant is
    what the route requires and it grants nothing: the route puts it in the WHERE clause and
    answers 404 when the row is not that tenant's, so naming another tenant yields nothing.

    `document_id` and `version_id` are deliberately NOT in the body — they are already in the
    request path. The same rule that makes `_tenant_of` refuse a header/body disagreement argues
    against stating them twice. The tenant travels in the body only, for that reason: one source.
    """
    inner = payload.get("payload")
    body: dict[str, object] = {}
    for key in ENVELOPE_FIELDS:
        value = payload.get(key)
        if isinstance(value, str) and value:
            body[key] = value
    body["payload"] = dict(inner) if isinstance(inner, Mapping) else {}
    return body


__all__ = [
    "BASE_URL_ENV",
    "DEFAULT_SERVICE_ID",
    "DEFAULT_TIMEOUT_SECONDS",
    "ENVELOPE_FIELDS",
    "MAX_ATTEMPTS",
    "SERVICE_ID_ENV",
    "TIMEOUT_ENV",
    "CallbackConfig",
    "CallbackRefusedError",
    "CallbackUnavailableError",
    "HttpOcrCallback",
]

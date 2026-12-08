"""The api unit's one Qdrant adapter: delete a document's points, then count what is left.

It exists for erasure only (`privacy.erasure_vectors`). The API never searches or writes vectors;
`worker-agent` indexes them. Every request is filtered on BOTH `tenant_id` and `document_id`,
built in one place (`document_filter`), so no call can reach another tenant's points.

No retry here, deliberately: the erasure orchestrator retries the whole store with backoff and
keeps the request open meanwhile, and a delete-then-count is idempotent. Each call is bounded by
`QDRANT_TIMEOUT_SECONDS`.

Every failure leaves as a `QdrantError` carrying a stable code. Nothing from a response body,
a filter value, the URL or the key is ever put in an error or a log line.
"""

from __future__ import annotations

from typing import Any, Final

from ..errors import InternalError
from .logging import StructuredLogger
from .settings import QDRANT_COLLECTION_SHAPE, Settings

_log = StructuredLogger()

# Shared with the eraser: a missing collection is a misconfiguration, never "zero points".
COLLECTION_MISSING: Final = "qdrant_collection_missing"


class QdrantError(Exception):
    """A Qdrant call that did not produce an answer. `code` is stable and safe to record."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def document_filter(*, tenant_id: str, document_id: str) -> dict[str, Any]:
    """The only filter this adapter sends. Both keys are mandatory; an empty one is refused."""
    if not tenant_id or not document_id:
        raise QdrantError("qdrant_filter_incomplete")
    return {
        "must": [
            {"key": "tenant_id", "match": {"value": tenant_id}},
            {"key": "document_id", "match": {"value": document_id}},
        ]
    }


class QdrantPoints:
    """`privacy.erasure_vectors.VectorPoints` over Qdrant's REST API."""

    __slots__ = ("_base", "_client")

    def __init__(self, *, url: str, collection: str, client: Any) -> None:
        if not QDRANT_COLLECTION_SHAPE.fullmatch(collection):
            raise QdrantError("qdrant_collection_invalid")
        self._base = f"{url.rstrip('/')}/collections/{collection}/points"
        self._client = client

    async def delete_document(self, *, tenant_id: str, document_id: str) -> None:
        body = {"filter": document_filter(tenant_id=tenant_id, document_id=document_id)}
        # `wait=true`: the count that follows must see the delete applied, not merely queued.
        await self._post("/delete?wait=true", body)

    async def count_document(self, *, tenant_id: str, document_id: str) -> int:
        body = {
            "filter": document_filter(tenant_id=tenant_id, document_id=document_id),
            # Exact, never estimated: this count is the erasure proof.
            "exact": True,
        }
        payload = await self._post("/count", body)
        result = payload.get("result") if isinstance(payload, dict) else None
        count = result.get("count") if isinstance(result, dict) else None
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise QdrantError("qdrant_bad_response")
        return count

    async def close(self) -> None:
        await self._client.aclose()

    async def _post(self, path: str, body: dict[str, Any]) -> Any:
        import httpx

        try:
            response = await self._client.post(f"{self._base}{path}", json=body)
        except httpx.TimeoutException:
            raise QdrantError("qdrant_timeout") from None
        except httpx.HTTPError:
            # The exception text quotes the URL; only the fact of failure leaves.
            raise QdrantError("qdrant_unreachable") from None
        status = int(response.status_code)
        if status == 404:
            raise QdrantError(COLLECTION_MISSING)
        if status >= 400:
            _log.error("qdrant.request_refused", status_code=status)
            raise QdrantError("qdrant_unauthorised" if status in (401, 403) else "qdrant_refused")
        try:
            return response.json()
        except ValueError:
            raise QdrantError("qdrant_bad_response") from None


def build_qdrant_points(settings: Settings, *, transport: Any = None) -> QdrantPoints | None:
    """The adapter when `QDRANT_URL` is set, else None. Resolving the key here fails at boot.

    `transport` is httpx's own seam, for the suite's `MockTransport`; None means the network.
    """
    if settings.qdrant_url is None:
        return None
    if settings.qdrant_api_key is None:
        # `Settings` already refuses this; repeated so the adapter can never run keyless.
        raise QdrantError("qdrant_key_missing")
    try:
        import httpx
    except ModuleNotFoundError as exc:
        # Closed at boot: a configured Qdrant that cannot be reached must not start silently.
        raise InternalError("no HTTP client is installed", reason_code="missing_driver") from exc

    client = httpx.AsyncClient(
        headers={"api-key": settings.qdrant_api_key.resolve()},
        timeout=httpx.Timeout(settings.qdrant_timeout_seconds),
        # A redirect would carry the api-key header to a host nobody configured.
        follow_redirects=False,
        limits=httpx.Limits(max_connections=2, max_keepalive_connections=1),
        transport=transport,
    )
    return QdrantPoints(
        url=settings.qdrant_url, collection=settings.qdrant_collection, client=client
    )


__all__ = [
    "COLLECTION_MISSING",
    "QdrantError",
    "QdrantPoints",
    "build_qdrant_points",
    "document_filter",
]

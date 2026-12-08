"""The `StoreEraser` for `qdrant.chunks`: delete a document's vectors, then count them exactly.

Kept out of `erasure_stores.py` (the PostgreSQL, Redis and queue adapters) because it is a
different store with a different failure vocabulary. The port is `VectorPoints`; the one
implementation is `core.qdrant_points.QdrantPoints`, injected by the composition root.

Vectors are written per document (`tenant_id` + `document_id` on every point), so only a
document-scoped request can be served. A subject or corpus request is a named refusal, never an
empty sweep: the request stays open until something can prove those points are gone.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol

from ..core.qdrant_points import COLLECTION_MISSING
from .erasure import ErasureTarget, StoreProof
from .schemas import RightsScope


class VectorPoints(Protocol):
    """The slice of a vector store the eraser needs. Both calls are tenant- and document-scoped.

    A failure is raised with a stable `code` attribute; `COLLECTION_MISSING` is the one code
    that means "this store is not where the configuration says".
    """

    async def delete_document(self, *, tenant_id: str, document_id: str) -> None: ...

    async def count_document(self, *, tenant_id: str, document_id: str) -> int: ...


class QdrantChunksEraser:
    """`erasure.StoreEraser` for `qdrant.chunks`. Idempotent: a re-run deletes nothing and proves."""

    __slots__ = ("_points",)

    def __init__(self, points: VectorPoints) -> None:
        self._points = points

    async def erase(self, target: ErasureTarget) -> StoreProof:
        if target.scope is not RightsScope.DOCUMENT or not target.document_id:
            return StoreProof.unverifiable(error_code="scope_not_supported")
        tenant_id, document_id = target.tenant_id, target.document_id
        try:
            await self._points.delete_document(tenant_id=tenant_id, document_id=document_id)
            residual = int(
                await self._points.count_document(tenant_id=tenant_id, document_id=document_id)
            )
        except Exception as exc:  # noqa: BLE001 - a store error becomes a verdict, never a crash
            code = _code_of(exc)
            if code == COLLECTION_MISSING:
                # Fails CLOSED as unverifiable, not proven: a wrong collection name would
                # otherwise count zero points and report an erasure that never touched the
                # real vectors. The request stays open until an operator fixes the setting.
                return StoreProof.unverifiable(error_code=code)
            return StoreProof.failed(error_code=code)
        # A non-zero residual is reported as measured; `erasure._run_one` keeps the request open.
        return StoreProof.proven(verified_at=datetime.now(UTC), residual_count=residual)


def _code_of(exc: BaseException) -> str:
    """The adapter's stable code, else the class name. Never the exception text."""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code[:64]
    return type(exc).__name__[:64].lower()


__all__ = ["QdrantChunksEraser", "VectorPoints"]

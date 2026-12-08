"""Qdrant vector store adapter: `VectorStorePort` (search) and `VectorIndexPort` (write side).

This adapter is optional (extra `qdrant`) and only instantiated when the operator
configures `QDRANT_URL` and `QDRANT_API_KEY` (or `QDRANT_API_KEY_PATH`).

Layout: one collection per embedding profile, one named vector (`embedding`), cosine distance,
keyword payload indexes on `tenant_id`, `document_id` and `corpus_id`. Every write and every
delete is scoped by tenant AND document; there is no call here that touches a whole tenant or a
whole collection. Qdrant is never the source of truth for ACL or versions: the payload carries
copies, and retrieval re-checks the results.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, ClassVar, Final

from docagent_shared.context import RequestContext
from docagent_shared.errors import DocAgentError
from docagent_shared.evidence import Chunk, Provenance, ScoredChunk, Sensitivity
from qdrant_client import QdrantClient
from qdrant_client.http import models as qmodels

from .indexer import (
    FIELD_ACL_ANY_OF,
    FIELD_ACL_VERSION,
    FIELD_CHUNK_ID,
    FIELD_CORPUS_ID,
    FIELD_DOCUMENT_ID,
    FIELD_EXPIRED,
    FIELD_FROZEN,
    FIELD_RAG_ENABLED,
    FIELD_SENSITIVITY,
    FIELD_TENANT_ID,
    VectorPoint,
)

# The vector field name in the collection
VECTOR_NAME: Final = "embedding"

# Not a security filter: it narrows a search to the run's own documents, because the API refuses
# any citation outside the documents a run names (`api/app/internal_runs.py`).
FILTER_DOCUMENT_ID_IN: Final = "document_id_in"

_INDEXED_FIELDS: Final = (FIELD_TENANT_ID, FIELD_DOCUMENT_ID, FIELD_CORPUS_ID)
# Bounds one upsert request; a document can produce thousands of chunks.
UPSERT_BATCH: Final = 128


class QdrantConfigurationError(DocAgentError):
    """Raised when Qdrant configuration is invalid."""

    # A ClassVar, not a `code=` keyword: `DocAgentError` files keywords under `details`, so the
    # earlier `DocAgentError(..., code=...)` calls all surfaced as the generic `docagent_error`.
    code: ClassVar[str] = "qdrant_configuration_invalid"


def _match(key: str, value: object) -> qmodels.FieldCondition:
    return qmodels.FieldCondition(key=key, match=qmodels.MatchValue(value=value))  # type: ignore[arg-type]


def _match_any(key: str, value: object) -> qmodels.FieldCondition | None:
    items = [str(item) for item in value] if isinstance(value, (list, tuple)) else []
    return qmodels.FieldCondition(key=key, match=qmodels.MatchAny(any=items)) if items else None


_EXACT_KEYS: Final[Mapping[str, str]] = {
    "tenant_id": FIELD_TENANT_ID,
    "corpus_id": FIELD_CORPUS_ID,
    "acl_version": FIELD_ACL_VERSION,
}
_BOOL_KEYS: Final[Mapping[str, str]] = {
    "rag_enabled": FIELD_RAG_ENABLED,
    "frozen": FIELD_FROZEN,
    "expired": FIELD_EXPIRED,
}
_ANY_KEYS: Final[Mapping[str, str]] = {
    "acl_any_of": FIELD_ACL_ANY_OF,
    "sensitivity_in": FIELD_SENSITIVITY,
    FILTER_DOCUMENT_ID_IN: FIELD_DOCUMENT_ID,
}


def _qdrant_filter(filters: Mapping[str, object]) -> qmodels.Filter | None:
    """Build a Qdrant filter from the mandatory filter set.

    The filter keys are defined in `rag/filters.py` and must all be understood.
    An unknown key is a configuration error, not a silent no-op.
    """
    must: list[qmodels.Condition] = []
    for key, value in filters.items():
        if key in _EXACT_KEYS:
            must.append(_match(_EXACT_KEYS[key], str(value)))
        elif key in _BOOL_KEYS:
            must.append(_match(_BOOL_KEYS[key], bool(value)))
        elif key in _ANY_KEYS:
            condition = _match_any(_ANY_KEYS[key], value)
            if condition is None and key == FILTER_DOCUMENT_ID_IN:
                # An empty document scope means "no document", never "every document".
                raise QdrantConfigurationError("document scope is empty")
            if condition is not None:
                must.append(condition)
        else:
            # Unknown filter key: fail closed per design
            raise QdrantConfigurationError(f"Unknown vector store filter key: {key}")
    return qmodels.Filter(must=must) if must else None


def _document_filter(
    tenant_id: str, document_id: str, match: Mapping[str, str] | None = None
) -> qmodels.Filter:
    must: list[qmodels.Condition] = [
        _match(FIELD_TENANT_ID, tenant_id),
        _match(FIELD_DOCUMENT_ID, document_id),
    ]
    must.extend(_match(key, value) for key, value in (match or {}).items())
    return qmodels.Filter(must=must)


def _payload_to_chunk(payload: dict[str, Any], score: float) -> ScoredChunk:
    """Convert a Qdrant payload to a ScoredChunk."""
    provenance = Provenance(
        document_id=payload["document_id"],
        version_id=payload["version_id"],
        content_hash=payload["content_hash"],
        page=int(payload["page"]),
        block_id=payload["block_id"],
    )
    chunk = Chunk(
        chunk_id=payload["chunk_id"],
        tenant_id=payload["tenant_id"],
        text=payload["text"],
        provenance=provenance,
        token_count=int(payload["token_count"]),
        sensitivity=Sensitivity(payload["sensitivity"]),
    )
    return ScoredChunk(chunk=chunk, score=score)


class QdrantVectorStore:
    """Sync Qdrant adapter implementing `VectorStorePort` and `rag.indexer.VectorIndexPort`."""

    def __init__(
        self,
        *,
        client: QdrantClient,
        collection_name: str = "docagent_chunks",
    ) -> None:
        self._client = client
        self._collection_name = collection_name

    def describe(self) -> str:
        return f"qdrant:{self._collection_name}"

    def search(
        self,
        vector: Sequence[float],
        *,
        ctx: RequestContext,
        top_k: int,
        filters: Mapping[str, object],
    ) -> list[ScoredChunk]:
        qdrant_filter = _qdrant_filter(filters)
        if not self._client.collection_exists(self._collection_name):
            return []  # nothing was ever indexed: an empty result, not an error
        results = self._client.query_points(
            collection_name=self._collection_name,
            query=list(vector),
            using=VECTOR_NAME,
            query_filter=qdrant_filter,
            limit=top_k,
            with_payload=True,
            score_threshold=0.0,
        )

        scored_chunks: list[ScoredChunk] = []
        for hit in results.points:
            if hit.payload is None:
                continue
            # Ensure the hit belongs to the requesting tenant (defence in depth)
            if hit.payload.get("tenant_id") != str(ctx.tenant_id):
                continue
            scored_chunks.append(_payload_to_chunk(hit.payload, hit.score))

        return scored_chunks

    def ensure_collection(self, dimension: int) -> None:
        if self._client.collection_exists(self._collection_name):
            return
        self._client.create_collection(
            collection_name=self._collection_name,
            vectors_config={
                VECTOR_NAME: qmodels.VectorParams(size=dimension, distance=qmodels.Distance.COSINE)
            },
        )
        for field in _INDEXED_FIELDS:
            self._client.create_payload_index(
                collection_name=self._collection_name,
                field_name=field,
                field_schema=qmodels.PayloadSchemaType.KEYWORD,
            )

    def count_current(self, *, tenant_id: str, document_id: str, match: Mapping[str, str]) -> int:
        if not self._client.collection_exists(self._collection_name):
            return 0
        result = self._client.count(
            collection_name=self._collection_name,
            count_filter=_document_filter(tenant_id, document_id, match),
            exact=True,
        )
        return int(result.count)

    def upsert(self, points: Sequence[VectorPoint]) -> None:
        for start in range(0, len(points), UPSERT_BATCH):
            batch = points[start : start + UPSERT_BATCH]
            self._client.upsert(
                collection_name=self._collection_name,
                points=[
                    qmodels.PointStruct(
                        id=point.point_id,
                        vector={VECTOR_NAME: point.vector},
                        payload=dict(point.payload),
                    )
                    for point in batch
                ],
                wait=True,
            )

    def delete_document(
        self, *, tenant_id: str, document_id: str, keep_chunk_ids: Collection[str]
    ) -> None:
        if not self._client.collection_exists(self._collection_name):
            return
        selector = _document_filter(tenant_id, document_id)
        if keep_chunk_ids:
            selector.must_not = [
                qmodels.FieldCondition(
                    key=FIELD_CHUNK_ID, match=qmodels.MatchAny(any=sorted(keep_chunk_ids))
                )
            ]
        self._client.delete(
            collection_name=self._collection_name,
            points_selector=qmodels.FilterSelector(filter=selector),
            wait=True,
        )

    def close(self) -> None:
        self._client.close()


def _api_key(environ: Mapping[str, str]) -> str:
    if key := environ.get("QDRANT_API_KEY", "").strip():
        return key
    if key_path := environ.get("QDRANT_API_KEY_PATH", "").strip():
        try:
            with open(key_path, encoding="utf-8") as key_file:
                key = key_file.read().strip()
        except OSError as exc:
            raise QdrantConfigurationError("Cannot read QDRANT_API_KEY_PATH") from exc
        if key:
            return key
    raise QdrantConfigurationError(
        "QDRANT_API_KEY or QDRANT_API_KEY_PATH is required when QDRANT_URL is set"
    )


def build_qdrant_store(environ: Mapping[str, str]) -> QdrantVectorStore | None:
    """Build a QdrantVectorStore from environment, or return None if not configured.

    Required env vars:
      - QDRANT_URL: e.g. http://qdrant:6333
      - QDRANT_API_KEY or QDRANT_API_KEY_PATH: API key for authentication

    Optional env vars:
      - QDRANT_COLLECTION: defaults to "docagent_chunks"
      - QDRANT_TIMEOUT_SECONDS: defaults to 30
    """
    url = environ.get("QDRANT_URL", "").strip()
    if not url:
        return None
    api_key = _api_key(environ)
    collection = environ.get("QDRANT_COLLECTION", "").strip() or "docagent_chunks"
    try:
        timeout = int(float(environ.get("QDRANT_TIMEOUT_SECONDS", "").strip() or "30"))
    except ValueError as exc:
        raise QdrantConfigurationError("QDRANT_TIMEOUT_SECONDS is not a number") from exc
    return QdrantVectorStore(
        client=QdrantClient(url=url, api_key=api_key, timeout=timeout),
        collection_name=collection,
    )

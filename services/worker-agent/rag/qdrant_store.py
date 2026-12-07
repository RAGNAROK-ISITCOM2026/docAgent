"""Qdrant vector store adapter implementing `VectorStorePort`.

This adapter is optional (extra `qdrant`) and only instantiated when the operator
configures `QDRANT_URL` and `QDRANT_API_KEY` (or `QDRANT_API_KEY_PATH`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

from qdrant_client import QdrantClient
from qdrant_client.http import models as qmodels

from docagent_shared.context import RequestContext
from docagent_shared.evidence import Chunk, Provenance, ScoredChunk, Sensitivity
from docagent_shared.errors import DocAgentError
from docagent_shared.ids import ChunkId, DocumentId, TenantId, VersionId
from docagent_shared.ports import VectorStorePort

if TYPE_CHECKING:  # pragma: no cover - typing only
    from docagent_shared.evidence import Chunk

# Qdrant payload field names (must match the indexer)
FIELD_TENANT_ID: Final = "tenant_id"
FIELD_CORPUS_ID: Final = "corpus_id"
FIELD_CHUNK_ID: Final = "chunk_id"
FIELD_DOCUMENT_ID: Final = "document_id"
FIELD_VERSION_ID: Final = "version_id"
FIELD_PAGE: Final = "page"
FIELD_BLOCK_ID: Final = "block_id"
FIELD_TEXT: Final = "text"
FIELD_TOKEN_COUNT: Final = "token_count"
FIELD_SENSITIVITY: Final = "sensitivity"
FIELD_ACL_ANY_OF: Final = "acl_any_of"
FIELD_ACL_VERSION: Final = "acl_version"
FIELD_RAG_ENABLED: Final = "rag_enabled"
FIELD_FROZEN: Final = "frozen"
FIELD_EXPIRED: Final = "expired"
FIELD_CONTENT_HASH: Final = "content_hash"

# The vector field name in the collection
VECTOR_NAME: Final = "embedding"


class QdrantConfigurationError(DocAgentError):
    """Raised when Qdrant configuration is invalid."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="qdrant_configuration_invalid")


def _qdrant_filter(filters: Mapping[str, object]) -> "qmodels.Filter | None":
    """Build a Qdrant filter from the mandatory filter set.

    The filter keys are defined in `rag/filters.py` and must all be understood.
    An unknown key is a configuration error, not a silent no-op.
    """
    from qdrant_client.http import models as qmodels

    must: list["qmodels.Condition"] = []

    for key, value in filters.items():
        if key == "tenant_id":
            must.append(qmodels.FieldCondition(key="tenant_id", match=qmodels.MatchValue(value=str(value))))
        elif key == "corpus_id":
            must.append(qmodels.FieldCondition(key="corpus_id", match=qmodels.MatchValue(value=str(value))))
        elif key == "acl_version":
            must.append(qmodels.FieldCondition(key="acl_version", match=qmodels.MatchValue(value=str(value))))
        elif key == "acl_any_of":
            tokens: list[str] = []
            if isinstance(value, (list, tuple)):
                tokens = [str(t) for t in value]
            if tokens:
                must.append(qmodels.FieldCondition(key="acl_any_of", match=qmodels.MatchAny(any=tokens)))
        elif key == "sensitivity_in":
            labels: list[str] = []
            if isinstance(value, (list, tuple)):
                labels = [str(s) for s in value]
            if labels:
                must.append(qmodels.FieldCondition(key="sensitivity", match=qmodels.MatchAny(any=labels)))
        elif key == "rag_enabled":
            must.append(qmodels.FieldCondition(key="rag_enabled", match=qmodels.MatchValue(value=bool(value))))
        elif key == "frozen":
            must.append(qmodels.FieldCondition(key="frozen", match=qmodels.MatchValue(value=bool(value))))
        elif key == "expired":
            must.append(qmodels.FieldCondition(key="expired", match=qmodels.MatchValue(value=bool(value))))
        else:
            # Unknown filter key: fail closed per design
            raise QdrantConfigurationError(f"Unknown vector store filter key: {key}")

    return qmodels.Filter(must=must) if must else None


def _payload_to_chunk(payload: dict[str, Any], score: float) -> "ScoredChunk":
    """Convert a Qdrant payload to a ScoredChunk."""
    from docagent_shared.evidence import Chunk, Provenance, ScoredChunk, Sensitivity
    from docagent_shared.ids import ChunkId, DocumentId, TenantId, VersionId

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
    """Sync Qdrant vector store adapter implementing `VectorStorePort`."""

    def __init__(
        self,
        *,
        url: str,
        api_key: str | None = None,
        collection_name: str = "docagent_chunks",
        timeout: int = 30,
    ) -> None:
        self._client = QdrantClient(
            url=url,
            api_key=api_key,
            timeout=timeout,
        )
        self._collection_name = collection_name

    def describe(self) -> str:
        return f"qdrant:{self._collection_name}"

    def search(
        self,
        vector: Sequence[float],
        *,
        ctx: "RequestContext",
        top_k: int,
        filters: Mapping[str, object],
    ) -> list["ScoredChunk"]:
        from qdrant_client.http import models as qmodels
        from docagent_shared.evidence import ScoredChunk
        from docagent_shared.context import RequestContext

        qdrant_filter = _qdrant_filter(filters)

        results = self._client.query_points(
            collection_name=self._collection_name,
            query=list(vector),
            query_filter=qdrant_filter,
            limit=top_k,
            with_payload=True,
            score_threshold=0.0,
        )

        scored_chunks: list["ScoredChunk"] = []
        for hit in results.points:
            if hit.payload is None:
                continue
            # Ensure the hit belongs to the requesting tenant (defence in depth)
            if hit.payload.get("tenant_id") != str(ctx.tenant_id):
                continue
            scored_chunks.append(_payload_to_chunk(hit.payload, hit.score))

        return scored_chunks

    def close(self) -> None:
        self._client.close()


def build_qdrant_store(environ: Mapping[str, str]) -> "QdrantVectorStore | None":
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

    api_key: str | None = None
    if key := environ.get("QDRANT_API_KEY", "").strip():
        api_key = key
    elif key_path := environ.get("QDRANT_API_KEY_PATH", "").strip():
        try:
            api_key = open(key_path).read().strip()
        except OSError as exc:
            raise DocAgentError(f"Cannot read QDRANT_API_KEY_PATH: {exc}", code="qdrant_configuration_invalid") from exc

    if not api_key:
        raise DocAgentError("QDRANT_API_KEY or QDRANT_API_KEY_PATH is required when QDRANT_URL is set", code="qdrant_configuration_invalid")

    collection = environ.get("QDRANT_COLLECTION", "").strip() or "docagent_chunks"
    timeout = int(float(environ.get("QDRANT_TIMEOUT_SECONDS", "30.0")))

    return QdrantVectorStore(
        url=url,
        api_key=api_key,
        collection_name=collection,
        timeout=timeout,
    )

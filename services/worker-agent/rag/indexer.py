"""Index one document: Document IR blocks -> chunks -> vectors -> points, new before old.

Pure and port-injected like the rest of `rag/`: no client is built here and nothing is imported
from a vector library, so the indexing rules are testable without Qdrant.

Rules enforced here, all fail closed:
- Only a document whose RAG the tenant enabled, and that is not frozen, is indexed. Otherwise its
  existing points are deleted, so a document whose opt-in was withdrawn leaves the index.
- A document with no ACL grant is readable by nobody (`policy.acl.evaluate` step 6), so nothing
  is indexed for it either. The ACL tokens come from the API's grants, never from the text.
- Freshness is ordered: the new points are written first, then every other point of the same
  document is deleted (`rag/README.md` section 5). A crash in between leaves extra, never missing.
- Already current (same version, embedding version, ACL version and chunk count) means no
  re-embedding: a run re-reads its document every time and CPU is the scarce resource here.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from docagent_shared.context import RequestContext
from docagent_shared.evidence import Chunk
from docagent_shared.ports import EmbeddingPort, LoggerPort
from pydantic import BaseModel, ConfigDict, Field

from .chunking import CHUNKING_STRATEGY_ID, DocumentBlock, chunk_document
from .embeddings import EmbeddingError, embed_chunks

# Payload keys. `qdrant_store` filters and decodes on the same names, so they live here once.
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
FIELD_EMBEDDING_MODEL: Final = "embedding_model"
FIELD_EMBEDDING_VERSION: Final = "embedding_version"
FIELD_CHUNK_STRATEGY: Final = "chunk_strategy"

# e5-small reads 512 model tokens. `estimate_tokens` is a character heuristic, and XLM-R splits
# French and Arabic finer than 4 chars/token, so chunks stay at half the window to keep the whole
# chunk inside it rather than letting the model truncate the end.
INDEX_MAX_TOKENS: Final = 256
INDEX_OVERLAP_TOKENS: Final = 32
INDEX_EMBED_BATCH: Final = 32

# Stable point ids: Qdrant wants a UUID or an integer, and the same chunk must land on the same
# point on every reindex so an upsert replaces rather than duplicates.
_POINT_NAMESPACE: Final = uuid.UUID("6f1c2d0e-5b8a-4c3e-9a7d-2e4b6c8d0f13")


@dataclass(frozen=True, slots=True)
class VectorPoint:
    point_id: str
    vector: list[float]
    payload: Mapping[str, object]


class VectorIndexPort(Protocol):
    """The write side of the vector store. Every call is scoped by tenant and document."""

    def ensure_collection(self, dimension: int) -> None: ...

    def count_current(self, *, tenant_id: str, document_id: str, match: Mapping[str, str]) -> int:
        """Points of this document whose payload equals `match` on every key."""
        ...

    def upsert(self, points: Sequence[VectorPoint]) -> None: ...

    def delete_document(
        self, *, tenant_id: str, document_id: str, keep_chunk_ids: Collection[str]
    ) -> None:
        """Delete this document's points except `keep_chunk_ids` (empty: delete them all)."""
        ...


class DocumentIndexScope(BaseModel):
    """The authorization facts about the document being indexed, as the API reported them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str = Field(min_length=1)
    document_id: str = Field(min_length=1)
    version_id: str = Field(min_length=1)
    corpus_id: str = Field(min_length=1)
    acl_version: str = Field(min_length=1)
    acl_tokens: tuple[str, ...]
    rag_enabled: bool
    frozen: bool


def acl_tokens_for(principals: Sequence[str], roles: Sequence[str]) -> tuple[str, ...]:
    """The document's grants in the token shape `rag.filters.acl_tokens` gives the caller."""
    tokens = {f"user:{p}" for p in principals if p.strip()}
    tokens.update(f"role:{r}" for r in roles if r.strip())
    return tuple(sorted(tokens))


def point_id_for(tenant_id: str, chunk_id: str) -> str:
    # The tenant is part of the id so two tenants can never address the same point, whatever
    # their document ids happen to be.
    return str(uuid.uuid5(_POINT_NAMESPACE, f"{tenant_id}\x1f{chunk_id}"))


def _skip_reason(scope: DocumentIndexScope) -> str | None:
    if not scope.rag_enabled:
        return "rag_not_enabled"
    if scope.frozen:
        return "document_frozen"
    if not scope.acl_tokens:
        return "no_acl_grant"
    return None


def _payload(
    chunk: Chunk, scope: DocumentIndexScope, model: str, version: str
) -> dict[str, object]:
    provenance = chunk.provenance
    return {
        FIELD_TENANT_ID: scope.tenant_id,
        FIELD_CORPUS_ID: scope.corpus_id,
        FIELD_DOCUMENT_ID: scope.document_id,
        FIELD_VERSION_ID: str(provenance.version_id),
        FIELD_CHUNK_ID: str(chunk.chunk_id),
        FIELD_PAGE: provenance.page,
        FIELD_BLOCK_ID: provenance.block_id,
        FIELD_CONTENT_HASH: provenance.content_hash,
        FIELD_TEXT: chunk.text,
        FIELD_TOKEN_COUNT: chunk.token_count,
        FIELD_SENSITIVITY: chunk.sensitivity.value,
        FIELD_ACL_ANY_OF: list(scope.acl_tokens),
        FIELD_ACL_VERSION: scope.acl_version,
        FIELD_RAG_ENABLED: True,
        FIELD_FROZEN: False,
        FIELD_EXPIRED: False,
        FIELD_EMBEDDING_MODEL: model,
        FIELD_EMBEDDING_VERSION: version,
        FIELD_CHUNK_STRATEGY: CHUNKING_STRATEGY_ID,
    }


def _current_match(scope: DocumentIndexScope, embedding_version: str) -> dict[str, str]:
    return {
        FIELD_VERSION_ID: scope.version_id,
        FIELD_ACL_VERSION: scope.acl_version,
        FIELD_EMBEDDING_VERSION: embedding_version,
        FIELD_CHUNK_STRATEGY: CHUNKING_STRATEGY_ID,
    }


@dataclass(frozen=True, slots=True)
class IndexDeps:
    embedder: EmbeddingPort
    index: VectorIndexPort
    logger: LoggerPort


def index_document(
    blocks: Sequence[DocumentBlock],
    scope: DocumentIndexScope,
    *,
    ctx: RequestContext,
    deps: IndexDeps,
) -> int:
    """Bring the document's points in line with `blocks`. Returns the indexed chunk count."""
    tenant, document = scope.tenant_id, scope.document_id
    reason = _skip_reason(scope)
    if reason is not None:
        deps.index.delete_document(tenant_id=tenant, document_id=document, keep_chunk_ids=())
        deps.logger.info("rag.index.skipped", reason_code=reason, **ctx.log_fields())
        return 0

    chunks = chunk_document(
        blocks,
        ctx=ctx,
        max_tokens=INDEX_MAX_TOKENS,
        overlap_tokens=INDEX_OVERLAP_TOKENS,
        logger=deps.logger,
    )
    descriptor = deps.embedder.describe()
    deps.index.ensure_collection(descriptor.dimension)
    match = _current_match(scope, descriptor.version)
    keep = {str(chunk.chunk_id) for chunk in chunks}
    current = bool(chunks) and deps.index.count_current(
        tenant_id=tenant, document_id=document, match=match
    ) == len(chunks)
    if current:
        # Still sweep: a crash between an earlier upsert and its delete left stale points.
        deps.index.delete_document(tenant_id=tenant, document_id=document, keep_chunk_ids=keep)
        deps.logger.info("rag.index.current", chunk_count=len(chunks), **ctx.log_fields())
        return len(chunks)

    points = _embed_points(chunks, scope, ctx=ctx, deps=deps)
    if points:
        deps.index.upsert(points)
    # New first, then old: never a window where the document has no points at all.
    deps.index.delete_document(tenant_id=tenant, document_id=document, keep_chunk_ids=keep)
    deps.logger.info("rag.index.completed", chunk_count=len(points), **ctx.log_fields())
    return len(points)


def _embed_points(
    chunks: Sequence[Chunk], scope: DocumentIndexScope, *, ctx: RequestContext, deps: IndexDeps
) -> list[VectorPoint]:
    if not chunks:
        return []
    descriptor = deps.embedder.describe()
    vectors = embed_chunks(
        chunks, ctx=ctx, port=deps.embedder, batch_size=INDEX_EMBED_BATCH, logger=deps.logger
    )
    by_id = {str(chunk.chunk_id): chunk for chunk in chunks}
    points: list[VectorPoint] = []
    for chunk_id, vector in vectors:
        if len(vector) != descriptor.dimension:
            # The collection was created at the descriptor's dimension; a mismatch is unusable.
            raise EmbeddingError("embedding dimension differs from the model descriptor")
        chunk = by_id[str(chunk_id)]
        points.append(
            VectorPoint(
                point_id=point_id_for(scope.tenant_id, str(chunk_id)),
                vector=vector,
                payload=_payload(chunk, scope, descriptor.model_id, descriptor.version),
            )
        )
    return points


__all__ = [
    "INDEX_MAX_TOKENS",
    "INDEX_OVERLAP_TOKENS",
    "DocumentIndexScope",
    "IndexDeps",
    "VectorIndexPort",
    "VectorPoint",
    "acl_tokens_for",
    "index_document",
    "point_id_for",
]

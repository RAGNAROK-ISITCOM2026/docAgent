"""`RunDocumentVectorStore`: the vector backend as one run sees it. Index first, then search.

Two decisions live here, both taken with the maintainer on 2026-12-08:

1. **Indexing happens at the start of a run**, on its first search, not on a queue after OCR.
   No new queue, no contract change; the cost is that a document becomes searchable only once a
   run has read it. The run's blocks come from the same ACL'd internal API read the lexical
   retriever uses, so this worker still never chooses which document it reads.
2. **Search is scoped to the run's own document.** The API refuses any citation outside the
   documents a run names (`api/app/internal_runs.py`), so a corpus-wide hit would fail the run.
   The scope is added as a filter inside the search AND re-checked on the results.

Retrieved and indexed text is UNTRUSTED DATA: it is embedded and stored, never evaluated,
formatted into a filter, or logged.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Protocol

from docagent_shared.context import RequestContext
from docagent_shared.errors import FieldInvariantError, TenantIsolationError
from docagent_shared.evidence import ScoredChunk
from docagent_shared.ids import DocumentId, RunId, TenantId, VersionId
from docagent_shared.ports import EmbeddingPort, LoggerPort

from rag.chunking import DocumentBlock
from rag.indexer import (
    DocumentIndexScope,
    IndexDeps,
    VectorIndexPort,
    acl_tokens_for,
    index_document,
)

from .internal_api import EvidenceBlocks

BlocksFetcher = Callable[..., EvidenceBlocks]


class IndexedStore(VectorIndexPort, Protocol):
    """Qdrant as this adapter needs it: the write side plus the filtered search."""

    def search(
        self,
        vector: Sequence[float],
        *,
        ctx: RequestContext,
        top_k: int,
        filters: Mapping[str, object],
    ) -> list[ScoredChunk]: ...


def document_blocks(blocks: EvidenceBlocks, tenant_id: TenantId) -> list[DocumentBlock]:
    """The API's evidence blocks as Document IR blocks for the chunker."""
    return [
        DocumentBlock(
            tenant_id=tenant_id,
            document_id=DocumentId(block.document_id),
            version_id=VersionId(block.version_id),
            content_hash=block.source_hash,
            page=block.page_number,
            block_id=block.block_id,
            text=block.text,
            sensitivity=block.sensitivity,
        )
        for block in blocks.blocks
        if block.text.strip()
    ]


def index_scope(blocks: EvidenceBlocks, tenant_id: TenantId) -> DocumentIndexScope | None:
    """The scope of the one document the run names, or None when it returned no block."""
    documents = {(b.document_id, b.version_id) for b in blocks.blocks}
    if not documents:
        return None
    if len(documents) != 1:
        # The endpoint serves one document version per run; anything else is a contract break.
        raise FieldInvariantError("evidence blocks span more than one document version")
    ((document_id, version_id),) = documents
    return DocumentIndexScope(
        tenant_id=str(tenant_id),
        document_id=document_id,
        version_id=version_id,
        corpus_id=blocks.corpus_id,
        acl_version=blocks.acl_version,
        acl_tokens=acl_tokens_for(blocks.acl_principals, blocks.acl_roles),
        rag_enabled=blocks.rag_enabled,
        frozen=blocks.frozen,
    )


class RunDocumentVectorStore:
    """`VectorStorePort` for one run. Indexes the run's document once, on the first search."""

    __slots__ = ("_blocks", "_deps", "_fetch", "_run_id", "_store", "_tenant_id")

    def __init__(
        self,
        *,
        fetch: BlocksFetcher,
        store: IndexedStore,
        passage_embedder: EmbeddingPort,
        run: tuple[RunId, TenantId],
        logger: LoggerPort,
    ) -> None:
        self._fetch = fetch
        self._store = store
        self._deps = IndexDeps(embedder=passage_embedder, index=store, logger=logger)
        self._run_id, self._tenant_id = run
        self._blocks: EvidenceBlocks | None = None

    def describe(self) -> str:
        return "qdrant/run-document"

    def _indexed(self, ctx: RequestContext) -> EvidenceBlocks:
        if self._blocks is None:
            blocks = self._fetch(run_id=self._run_id, tenant_id=self._tenant_id)
            scope = index_scope(blocks, self._tenant_id)
            if scope is not None:
                index_document(
                    document_blocks(blocks, self._tenant_id), scope, ctx=ctx, deps=self._deps
                )
            self._blocks = blocks
        return self._blocks

    def search(
        self,
        vector: Sequence[float],
        *,
        ctx: RequestContext,
        top_k: int,
        filters: Mapping[str, object],
    ) -> list[ScoredChunk]:
        if str(ctx.run_id) != str(self._run_id) or str(ctx.tenant_id) != str(self._tenant_id):
            raise TenantIsolationError("vector store bound to another run", tenant_id=ctx.tenant_id)
        if filters.get("tenant_id") != str(ctx.tenant_id):
            raise TenantIsolationError("filter tenant is not the caller", tenant_id=ctx.tenant_id)
        blocks = self._indexed(ctx)
        if filters.get("acl_version") != blocks.acl_version:
            # The ACL moved between the command and the read: fail closed, start a new run.
            raise FieldInvariantError("acl_version drifted during the run")
        if filters.get("corpus_id") != blocks.corpus_id:
            raise FieldInvariantError("evidence corpus is not the run's corpus")
        documents = sorted({block.document_id for block in blocks.blocks})
        if not documents:
            return []
        # The tenant is restated from the run's context, not inherited from `filters`: the query
        # carries its own scope, and `ci-verify-tenant-scoping.sh` can see it.
        scoped = {**filters, "tenant_id": str(ctx.tenant_id), "document_id_in": tuple(documents)}
        hits = self._store.search(vector, ctx=ctx, top_k=top_k, filters=scoped)
        # Re-checked, not trusted: a hit outside the run's documents would fail the run's outputs.
        return [hit for hit in hits if str(hit.chunk.provenance.document_id) in documents]


__all__ = [
    "IndexedStore",
    "RunDocumentVectorStore",
    "document_blocks",
    "index_scope",
]

"""Deterministic synthetic corpora for the integration suite."""

from __future__ import annotations

from collections.abc import Sequence

from docagent_shared.evidence import Chunk, Provenance, ScoredChunk, Sensitivity
from docagent_shared.ids import ChunkId, DocumentId, TenantId, VersionId

TENANT_A = TenantId("tenant-a")
TENANT_B = TenantId("tenant-b")


def chunk(
    text: str,
    *,
    document: str = "doc-1",
    tenant_id: TenantId = TENANT_A,
    index: int = 1,
    sensitivity: Sensitivity = Sensitivity.INTERNAL,
) -> Chunk:
    return Chunk(
        chunk_id=ChunkId(f"{tenant_id}-{document}-c{index}"),
        tenant_id=tenant_id,
        text=text,
        provenance=Provenance(
            document_id=DocumentId(document),
            version_id=VersionId(f"{document}-v1"),
            content_hash="sha256:" + f"{document}{index}".encode().hex().ljust(64, "0")[:64],
            page=index,
            block_id=f"b{index}",
        ),
        token_count=max(1, len(text.split())),
        sensitivity=sensitivity,
    )


def corpus(
    items: Sequence[tuple[str, str]],
    *,
    tenant_id: TenantId = TENANT_A,
    top_score: float = 0.90,
    sensitivity: Sensitivity = Sensitivity.INTERNAL,
) -> list[ScoredChunk]:
    """`items` is (text, document_id); scores descend by a fixed step so order never wobbles."""
    return [
        ScoredChunk(
            chunk=chunk(
                text,
                document=document,
                tenant_id=tenant_id,
                index=index + 1,
                sensitivity=sensitivity,
            ),
            score=round(top_score - index * 0.01, 4),
        )
        for index, (text, document) in enumerate(items)
    ]


def retext(scored: ScoredChunk, text: str) -> ScoredChunk:
    """Same chunk, different text: isolates the effect of passage content on the pipeline."""
    return ScoredChunk(
        chunk=scored.chunk.model_copy(update={"text": text}),
        score=scored.score,
        rerank_score=scored.rerank_score,
    )

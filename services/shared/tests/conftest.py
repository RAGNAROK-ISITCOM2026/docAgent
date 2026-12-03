from __future__ import annotations

from datetime import UTC, datetime

import pytest

from docagent_shared import (
    Chunk,
    ChunkId,
    CorrelationId,
    DocumentId,
    EvidencePack,
    Provenance,
    RequestContext,
    Role,
    RunId,
    ScoredChunk,
    SectionKind,
    SectionSpec,
    Sensitivity,
    Subject,
    SubjectDomain,
    SubjectIntent,
    TenantId,
    VersionId,
)

SECRET_QUESTION = "Quelle est la responsabilite de Madame Benali dans ce contrat?"
SECRET_BODY = "Clause 4: Madame Benali engage sa responsabilite personnelle."


def make_subject(**overrides: object) -> Subject:
    fields: dict[str, object] = {
        "text": SECRET_QUESTION,
        "language": "fr",
        "intent": SubjectIntent.AUDIT,
        "domain": SubjectDomain.LEGAL,
        "entities": ("responsabilite", "contrat"),
        "confidence": 0.82,
    }
    fields.update(overrides)
    return Subject(**fields)  # type: ignore[arg-type]


def make_provenance(document_id: str = "doc-1", page: int = 3) -> Provenance:
    return Provenance(
        document_id=DocumentId(document_id),
        version_id=VersionId("ver-1"),
        content_hash="sha256:0ab1",
        page=page,
        block_id=f"p{page}-b2",
    )


def make_chunk(
    chunk_id: str = "chunk-1",
    tenant_id: str = "tenant-a",
    text: str = SECRET_BODY,
    document_id: str = "doc-1",
) -> Chunk:
    return Chunk(
        chunk_id=ChunkId(chunk_id),
        tenant_id=TenantId(tenant_id),
        text=text,
        provenance=make_provenance(document_id),
        token_count=24,
        sensitivity=Sensitivity.CONFIDENTIAL,
    )


def make_scored(score: float = 0.71, **chunk_kwargs: str) -> ScoredChunk:
    return ScoredChunk(chunk=make_chunk(**chunk_kwargs), score=score)


def make_pack(*scored: ScoredChunk, truncated: bool = False) -> EvidencePack:
    return EvidencePack(
        subject=make_subject(),
        chunks=scored or (make_scored(),),
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        corpus_id="corpus-legal",
        truncated=truncated,
    )


def make_spec(section_id: str = "sec-1", **overrides: object) -> SectionSpec:
    fields: dict[str, object] = {
        "section_id": section_id,
        "kind": SectionKind.FINDINGS,
        "title_key": "report.section.findings",
        "required": True,
        "min_evidence": 1,
        "max_tokens": 800,
    }
    fields.update(overrides)
    return SectionSpec(**fields)  # type: ignore[arg-type]


@pytest.fixture
def ctx() -> RequestContext:
    return RequestContext(
        tenant_id=TenantId("tenant-a"),
        user_id="user-1",
        roles=frozenset({Role.READER}),
        acl_version="acl-7",
        corpus_id="corpus-legal",
        run_id=RunId("run-1"),
        correlation_id=CorrelationId("corr-1"),
    )

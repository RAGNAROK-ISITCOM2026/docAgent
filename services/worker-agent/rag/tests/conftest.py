"""Shared fixtures: no network, no store, no provider — ports are fakes."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from docagent_shared.evidence import Chunk, Provenance, ScoredChunk, Sensitivity
from docagent_shared.ids import ChunkId, DocumentId, TenantId, VersionId
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent

TENANT = TenantId("tenant-a")


class RecordingLogger:
    """Captures log calls so a test can assert no text was logged."""

    def __init__(self) -> None:
        self.records: list[tuple[str, str, dict[str, object]]] = []

    def info(self, event: str, **fields: object) -> None:
        self.records.append(("info", event, fields))

    def warn(self, event: str, **fields: object) -> None:
        self.records.append(("warn", event, fields))

    def error(self, event: str, **fields: object) -> None:
        self.records.append(("error", event, fields))


class FrozenClock:
    def __init__(self, moment: datetime | None = None) -> None:
        self._moment = moment or datetime(2026, 12, 2, 9, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._moment


STRONG_HASH = "a" * 64  # a verifiable content hash
WEAK_HASH = "a1b2"  # a placeholder: present, but too short to verify


def make_chunk(
    chunk_id: str,
    document_id: str,
    text: str,
    *,
    tokens: int = 10,
    page: int = 1,
    content_hash: str = STRONG_HASH,
    block: str = "b1",
    version: str = "v1",
) -> Chunk:
    return Chunk(
        chunk_id=ChunkId(chunk_id),
        tenant_id=TENANT,
        text=text,
        provenance=Provenance(
            document_id=DocumentId(document_id),
            version_id=VersionId(version),
            content_hash=content_hash,
            page=page,
            block_id=block,
        ),
        token_count=tokens,
        sensitivity=Sensitivity.INTERNAL,
    )


def scored(
    chunk_id: str,
    document_id: str,
    text: str,
    score: float,
    *,
    tokens: int = 10,
    rerank_score: float | None = None,
    page: int = 1,
    content_hash: str = STRONG_HASH,
    block: str = "b1",
    version: str = "v1",
) -> ScoredChunk:
    return ScoredChunk(
        chunk=make_chunk(
            chunk_id,
            document_id,
            text,
            tokens=tokens,
            page=page,
            content_hash=content_hash,
            block=block,
            version=version,
        ),
        score=score,
        rerank_score=rerank_score,
    )


@pytest.fixture
def logger() -> RecordingLogger:
    return RecordingLogger()


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock()


@pytest.fixture
def subject() -> Subject:
    return Subject(
        text="Quelles sont les obligations de paiement du contrat ?",
        language="fr",
        intent=SubjectIntent.EXTRACT,
        domain=SubjectDomain.LEGAL,
        entities=("obligations", "paiement", "contrat"),
        confidence=0.81,
    )

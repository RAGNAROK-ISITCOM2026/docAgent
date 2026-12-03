"""Evidence: chunks, their provenance, the pack handed to the renderer, and its statistics."""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import FieldInvariantError, TenantIsolationError
from .ids import ChunkId, DocumentId, TenantId, VersionId
from .subject import Subject


class Sensitivity(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    SENSITIVE = "sensitive"

    @property
    def rank(self) -> int:
        """Ordering for restrictiveness comparisons; higher is more restrictive."""
        return _SENSITIVITY_RANK[self]

    @classmethod
    def most_restrictive(cls) -> Sensitivity:
        return cls.SENSITIVE

    @classmethod
    def resolve(cls, value: object) -> Sensitivity:
        """Fail closed: missing, unknown or unparseable sensitivity becomes SENSITIVE."""
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                return cls(value.strip().lower())
            except ValueError:
                return cls.SENSITIVE
        return cls.SENSITIVE

    @classmethod
    def strictest(cls, values: Iterable[object]) -> Sensitivity:
        """Aggregate sensitivity of a set; an empty set is SENSITIVE, not PUBLIC."""
        resolved = [cls.resolve(value) for value in values]
        if not resolved:
            return cls.SENSITIVE
        return max(resolved, key=lambda level: level.rank)


_SENSITIVITY_RANK: dict[Sensitivity, int] = {
    Sensitivity.PUBLIC: 0,
    Sensitivity.INTERNAL: 1,
    Sensitivity.CONFIDENTIAL: 2,
    Sensitivity.SENSITIVE: 3,
}


def _finite(value: float, name: str) -> float:
    # NaN and inf break deterministic ordering and silently poison budget arithmetic.
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return value


class Provenance(BaseModel):
    # packages/contracts is the source of truth for the wire format, and it names these
    # `source_hash` and `page_number`. Aliases make serialisation contract-conformant without
    # renaming the attribute across every caller; both spellings are accepted on input.
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    document_id: DocumentId
    version_id: VersionId
    content_hash: str = Field(
        serialization_alias="source_hash",
        validation_alias=AliasChoices("source_hash", "content_hash"),
    )
    page: int = Field(
        ge=1,
        serialization_alias="page_number",
        validation_alias=AliasChoices("page_number", "page"),
    )
    block_id: str

    @field_validator("document_id", "version_id", "content_hash", "block_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty identifier")
        return value


class Chunk(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: ChunkId
    tenant_id: TenantId
    text: str = Field(repr=False)  # document content: kept out of every repr, str and log line
    provenance: Provenance
    token_count: int = Field(ge=0)
    sensitivity: Sensitivity

    @field_validator("chunk_id", "tenant_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty identifier")
        return value

    @field_validator("text")
    @classmethod
    def _text_present(cls, value: str) -> str:
        if not value.strip():
            raise FieldInvariantError("chunk text must not be empty")
        return value

    def __repr__(self) -> str:
        return (
            f"Chunk(chunk_id={self.chunk_id!r}, tenant_id={self.tenant_id!r}, "
            f"document_id={self.provenance.document_id!r}, page={self.provenance.page}, "
            f"sensitivity={self.sensitivity.value!r}, token_count={self.token_count}, "
            f"text_chars={len(self.text)})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def log_fields(self) -> dict[str, object]:
        return {
            "chunk_id": self.chunk_id,
            "tenant_id": self.tenant_id,
            "document_id": self.provenance.document_id,
            "version_id": self.provenance.version_id,
            "page": self.provenance.page,
            "sensitivity": self.sensitivity.value,
            "token_count": self.token_count,
        }


class ScoredChunk(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk: Chunk
    score: float
    rerank_score: float | None = None

    @field_validator("score")
    @classmethod
    def _score_finite(cls, value: float) -> float:
        return _finite(value, "score")

    @field_validator("rerank_score")
    @classmethod
    def _rerank_finite(cls, value: float | None) -> float | None:
        return None if value is None else _finite(value, "rerank_score")

    @property
    def effective_score(self) -> float:
        """Rerank wins when present; one accessor so every module ranks identically."""
        return self.score if self.rerank_score is None else self.rerank_score


class SectionAssignment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    section_id: str
    chunk_ids: tuple[ChunkId, ...]

    @field_validator("section_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("section_id must be non-empty")
        return value

    @field_validator("chunk_ids")
    @classmethod
    def _unique(cls, value: tuple[ChunkId, ...]) -> tuple[ChunkId, ...]:
        if len(set(value)) != len(value):
            raise ValueError("chunk_ids must be unique within a section assignment")
        return value


class EvidencePack(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: Subject
    chunks: tuple[ScoredChunk, ...]
    retrieved_at: datetime
    corpus_id: str
    truncated: bool
    assignments: tuple[SectionAssignment, ...] = ()  # per-section plan; empty before budgeting

    @field_validator("corpus_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("corpus_id must be non-empty")
        return value

    @model_validator(mode="after")
    def _single_tenant(self) -> EvidencePack:
        tenants = {scored.chunk.tenant_id for scored in self.chunks}
        if len(tenants) > 1:
            # A pack spanning two tenants is a leak, not a warning: refuse to exist.
            raise TenantIsolationError(
                "evidence pack mixes tenants",
                tenant_count=len(tenants),
                chunk_count=len(self.chunks),
                corpus_id=self.corpus_id,
            )
        return self

    @model_validator(mode="after")
    def _assignments_consistent(self) -> EvidencePack:
        section_ids = [assignment.section_id for assignment in self.assignments]
        if len(set(section_ids)) != len(section_ids):
            raise FieldInvariantError("duplicate section_id in evidence assignments")
        known = {scored.chunk.chunk_id for scored in self.chunks}
        for assignment in self.assignments:
            unknown = [cid for cid in assignment.chunk_ids if cid not in known]
            if unknown:
                raise FieldInvariantError(
                    "evidence assignment references chunks absent from the pack",
                    section_id=assignment.section_id,
                    unknown_count=len(unknown),
                )
        return self

    @property
    def tenant_id(self) -> TenantId | None:
        """The pack's single tenant, or None when empty. Used by the post-retrieval re-check."""
        for scored in self.chunks:
            return scored.chunk.tenant_id
        return None

    @property
    def is_empty(self) -> bool:
        return not self.chunks

    def ranked(self) -> tuple[ScoredChunk, ...]:
        """Best first; ties broken by chunk_id so the order is reproducible."""
        return tuple(
            sorted(self.chunks, key=lambda scored: (-scored.effective_score, scored.chunk.chunk_id))
        )

    def for_section(self, section_id: str) -> tuple[ScoredChunk, ...]:
        """Chunks planned for a section; the whole ranked pack when nothing was assigned yet."""
        by_id = {scored.chunk.chunk_id: scored for scored in self.chunks}
        for assignment in self.assignments:
            if assignment.section_id == section_id:
                return tuple(by_id[cid] for cid in assignment.chunk_ids)
        return self.ranked()

    def log_fields(self) -> dict[str, object]:
        return {
            "corpus_id": self.corpus_id,
            "chunk_count": len(self.chunks),
            "truncated": self.truncated,
            "tenant_id": self.tenant_id,
        }


class EvidenceProfile(BaseModel):
    # Statistics only, no text field, by design: structure selection must never see passage
    # content, because retrieved content is untrusted data and could otherwise steer the outline.
    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_count: int = Field(ge=0)
    distinct_documents: int = Field(ge=0)
    chunks_with_dates: int = Field(ge=0)
    numeric_dense_chunks: int = Field(ge=0)
    max_score: float
    languages: frozenset[str]

    @field_validator("max_score")
    @classmethod
    def _score_finite(cls, value: float) -> float:
        return _finite(value, "max_score")

    @field_validator("languages")
    @classmethod
    def _languages_clean(cls, value: frozenset[str]) -> frozenset[str]:
        if any(not language.strip() for language in value):
            raise ValueError("languages must not contain blank tags")
        return frozenset(language.strip().lower() for language in value)

    @model_validator(mode="after")
    def _counts_coherent(self) -> EvidenceProfile:
        for name in ("distinct_documents", "chunks_with_dates", "numeric_dense_chunks"):
            if getattr(self, name) > self.chunk_count:
                raise ValueError(f"{name} cannot exceed chunk_count")
        if self.chunk_count > 0 and self.distinct_documents == 0:
            raise ValueError("a non-empty profile must count at least one distinct document")
        return self

    @property
    def is_empty(self) -> bool:
        return self.chunk_count == 0

    def log_fields(self) -> dict[str, object]:
        return {
            "chunk_count": self.chunk_count,
            "distinct_documents": self.distinct_documents,
            "chunks_with_dates": self.chunks_with_dates,
            "numeric_dense_chunks": self.numeric_dense_chunks,
            "max_score": round(self.max_score, 4),
            "language_count": len(self.languages),
        }


__all__ = [
    "Chunk",
    "EvidencePack",
    "EvidenceProfile",
    "Provenance",
    "ScoredChunk",
    "SectionAssignment",
    "Sensitivity",
]

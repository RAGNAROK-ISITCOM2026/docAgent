"""Pydantic request/response models mirroring `packages/contracts/openapi/api-v1.yaml`.

`extra="forbid"` everywhere: an unexpected field is a contract drift or an injection attempt, not
something to pass through. No model carries document text — the library surface is metadata only.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from docagent_shared import Sensitivity
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
]
ContentHash = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]


class DocumentState(StrEnum):
    QUARANTINED = "quarantined"
    SCANNING = "scanning"
    ACCEPTED = "accepted"
    EXTRACTING = "extracting"
    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"
    ERASED = "erased"


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DocumentAccepted(_Model):
    document_id: Identifier
    version_id: Identifier
    state: DocumentState
    job_id: Identifier


class DocumentVersion(_Model):
    version_id: Identifier
    content_hash: ContentHash
    created_at: datetime


class Document(_Model):
    document_id: Identifier
    corpus_id: Identifier | None = None
    state: DocumentState
    sensitivity: Sensitivity
    page_count: int | None = Field(default=None, ge=0)
    content_hash: ContentHash
    needs_review: bool = False
    created_at: datetime
    # Indexing happens only when the tenant enabled RAG for this document.
    rag_enabled: bool = False


class DocumentPage(_Model):
    items: tuple[Document, ...]
    next_cursor: str | None = None


class DocumentListQuery(_Model):
    corpus_id: Identifier | None = None
    state: DocumentState | None = None
    limit: int = Field(default=25, ge=1, le=100)
    cursor: Annotated[str, StringConstraints(max_length=512)] | None = None


class UploadDeclaration(_Model):
    """What the client declares at upload. Both sensitivity and legal basis are mandatory inputs;
    an absent or unrecognised sensitivity is stored as Sensitive by `sensitivity.resolve`."""

    corpus_id: Identifier
    declared_media_type: Annotated[str, StringConstraints(max_length=128)]
    declared_byte_count: int = Field(ge=1)
    declared_page_count: int | None = Field(default=None, ge=0)
    sensitivity: Sensitivity | None = None
    legal_basis_ref: Identifier | None = None


class Provenance(_Model):
    """Required on every claim and citation: one page, one block, one hashed version."""

    document_id: Identifier
    version_id: Identifier
    source_hash: ContentHash
    page_number: int = Field(ge=1)
    block_id: Identifier


__all__ = [
    "ContentHash",
    "Document",
    "DocumentAccepted",
    "DocumentListQuery",
    "DocumentPage",
    "DocumentState",
    "DocumentVersion",
    "Identifier",
    "Provenance",
    "UploadDeclaration",
]

"""Pydantic request/response models mirroring `packages/contracts/openapi/api-v1.yaml`.

`extra="forbid"` everywhere: an unexpected field is a contract drift or an injection attempt, not
something to pass through.

The *library* surface is metadata only, and every model here was metadata only until
`DocumentTextPage`. That one is the deliberate exception: it carries extracted document text,
because a reader that cannot show the text it extracted is not a reader. Three rules travel with
it and are not negotiable — the text goes to an authorised caller and is **never logged** (the log
allowlist forbids `text`, `content` and their family outright); it is **untrusted data**, rendered
through `apps/web`'s `DocumentText`/`asDisplayText` and never read as an instruction; and the route
producing it re-checks the ACL on the result, because this is the one response whose body *is* the
document.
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


class BlockBox(_Model):
    """Where a block sits on its page: fractions of the page width/height, 0 = left/top.

    In the stored page frame (rotation is recorded, not corrected). The /text projection builds
    one only from a box that is in range and ordered; anything else becomes `null`, never a 500.
    """

    x0: float = Field(ge=0.0, le=1.0)
    y0: float = Field(ge=0.0, le=1.0)
    x1: float = Field(ge=0.0, le=1.0)
    y1: float = Field(ge=0.0, le=1.0)


class DocumentTextBlock(_Model):
    """One extracted block. `text` is document content: untrusted, and never logged."""

    block_id: Identifier
    text: str
    # The block's own language, when the IR knows it. It is what lets a bilingual document render
    # readably: the interface stays in the interface locale while each block keeps its direction.
    language: str | None = Field(default=None, max_length=16)
    kind: str | None = Field(default=None, max_length=32)
    reading_index: int | None = Field(default=None, ge=0)
    # Extraction confidence, when the extractor reported one (1.0 for a native text layer).
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    bbox: BlockBox | None = None


class DocumentTextPage(_Model):
    """One page of extracted text, projected from the stored Document IR.

    A projection, not the IR: bounding boxes, per-block provenance, engine ids and confidences
    stay out, because a reader does not need them and every field returned is a field that has
    to be justified. `needs_review` is kept — it is the only quality signal in force, and a
    reader must be able to see that a page was flagged rather than trust it silently.
    """

    page_number: int = Field(ge=1)
    language: str | None = Field(default=None, max_length=16)
    source: str | None = Field(default=None, max_length=32)
    needs_review: bool = False
    # Required by the contract, so no default: a page always carries the array,
    # empty when nothing was extracted from it.
    blocks: tuple[DocumentTextBlock, ...]


class DocumentText(_Model):
    """The reader's payload for one immutable version."""

    document_id: Identifier
    version_id: Identifier
    # The digest of the IR bytes this text was read from, after they were verified against it.
    # Returned so a caller can tell two reads of "the same" version apart if the object ever
    # changes underneath them.
    ir_sha256: ContentHash
    page_count: int = Field(ge=0)
    pages: tuple[DocumentTextPage, ...]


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
    "BlockBox",
    "ContentHash",
    "Document",
    "DocumentAccepted",
    "DocumentListQuery",
    "DocumentPage",
    "DocumentState",
    "DocumentText",
    "DocumentTextBlock",
    "DocumentTextPage",
    "DocumentVersion",
    "Identifier",
    "Provenance",
    "UploadDeclaration",
]

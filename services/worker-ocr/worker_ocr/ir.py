"""Document IR: the only output of this worker that anything downstream is allowed to read.

Two invariants hold this module together:

1. **Every block carries full provenance** — document, version, content hash, page and block id.
   A block without it raises `ProvenanceMissingError` instead of being stored. Every downstream
   citation, every review decision and every erasure proof walks that chain.
2. **Text is stored exactly as extracted.** No normalisation, no re-ordering, no bidi rewriting.
   Reading order is the extractor's output, preserved verbatim, which is what keeps Modern
   Standard Arabic and bilingual French/Arabic pages recoverable.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, Self, runtime_checkable

from docagent_shared.evidence import Provenance, Sensitivity
from docagent_shared.ids import DocumentId, TenantId, VersionId
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import ProvenanceMismatchError, ProvenanceMissingError
from .textnorm import Script, dominant_script

IR_VERSION = "1.0"

# A native text layer is the author's own text, not a recognition guess, so it is not scored by
# an OCR confidence. It is still subject to the garbled-layer check in `native.py`.
NATIVE_TEXT_CONFIDENCE = 1.0


class BlockKind(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    TABLE_CELL = "table_cell"
    CAPTION = "caption"
    HEADER = "header"
    FOOTER = "footer"
    OTHER = "other"


class TextSource(StrEnum):
    NATIVE_TEXT_LAYER = "native_text_layer"
    OCR = "ocr"


class PageStatus(StrEnum):
    EXTRACTED = "extracted"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"


class OcrStatus(StrEnum):
    """Job-level status reported back to the API."""

    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"
    QUARANTINED = "quarantined"
    REJECTED = "rejected"


class ReviewReason(StrEnum):
    LOW_PAGE_CONFIDENCE = "low_page_confidence"
    LOW_BLOCK_CONFIDENCE = "low_block_confidence"
    PAGE_FAILED = "page_failed"
    EMPTY_EXTRACTION = "empty_extraction"
    MISSING_TEXT_LAYER = "missing_text_layer"
    GARBLED_TEXT = "garbled_text"
    MIXED_SCRIPT_BLOCK = "mixed_script_block"
    SUSPICIOUS_LAYOUT = "suspicious_layout"


class BBox(BaseModel):
    """Extractor coordinates in page points, origin top-left.

    Present only when the extractor actually produced coordinates — never invented. Out-of-page
    boxes are accepted here on purpose: `review.py` treats them as a layout signal, and silently
    clamping them would hide the very defect worth reviewing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    x0: float
    y0: float
    x1: float
    y1: float

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            raise ValueError("bbox must have x1 > x0 and y1 > y0")
        return self

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def area(self) -> float:
        return self.width * self.height

    def iou(self, other: BBox) -> float:
        """Intersection over union; 0.0 when the boxes do not overlap."""
        dx = min(self.x1, other.x1) - max(self.x0, other.x0)
        dy = min(self.y1, other.y1) - max(self.y0, other.y0)
        if dx <= 0 or dy <= 0:
            return 0.0
        intersection = dx * dy
        union = self.area + other.area - intersection
        return intersection / union if union > 0 else 0.0

    def within(self, width: float, height: float, *, tolerance: float = 1.0) -> bool:
        return (
            self.x0 >= -tolerance
            and self.y0 >= -tolerance
            and self.x1 <= width + tolerance
            and self.y1 <= height + tolerance
        )


def make_block_id(page_number: int, index: int) -> str:
    """Stable within a version: page plus position in the extractor's reading order."""
    return f"p{page_number:04d}-b{index:03d}"


class BlockDraft(BaseModel):
    """Extractor output for one block, before it is bound to a document version."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: BlockKind
    text: str = Field(repr=False)  # document content: never in a repr, never in a log
    confidence: float = Field(ge=0.0, le=1.0)
    bbox: BBox | None = None
    language: str | None = None

    def __repr__(self) -> str:
        return (
            f"BlockDraft(kind={self.kind.value!r}, confidence={self.confidence}, "
            f"text_chars={len(self.text)}, has_bbox={self.bbox is not None})"
        )

    __str__ = __repr__


class PageDraft(BaseModel):
    """One page as the extractors left it: route, blocks, timings and failure code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page_number: int = Field(ge=1)
    source: TextSource
    blocks: tuple[BlockDraft, ...] = ()
    language: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    failed: bool = False
    error_code: str | None = None
    width: float | None = Field(default=None, gt=0.0)
    height: float | None = Field(default=None, gt=0.0)
    engine_id: str | None = None
    duration_ms: int = Field(default=0, ge=0)
    has_text_layer: bool = False
    garbled: bool = False

    @model_validator(mode="after")
    def _failure_is_explicit(self) -> Self:
        if self.failed and not self.error_code:
            raise ValueError("a failed page must carry an error_code")
        return self

    @property
    def effective_confidence(self) -> float:
        return self.confidence if self.confidence is not None else page_confidence(self.blocks)

    def log_fields(self) -> dict[str, object]:
        return {
            "page": self.page_number,
            "source": self.source.value,
            "block_count": len(self.blocks),
            "confidence": round(self.effective_confidence, 4),
            "failed": self.failed,
            "error_code": self.error_code,
            "duration_ms": self.duration_ms,
            "engine_id": self.engine_id,
        }


def page_confidence(blocks: Sequence[BlockDraft]) -> float:
    """Character-weighted mean: one confident stamp must not outweigh a doubtful paragraph."""
    weighted = 0.0
    total = 0
    for block in blocks:
        weight = max(len(block.text), 1)
        weighted += block.confidence * weight
        total += weight
    if total == 0:
        return 0.0
    return weighted / total


@runtime_checkable
class PageAssessment(Protocol):
    """What `review.assess_page` returns. Injected into the builder so the IR module never
    depends on the thresholds, and so an IR can never be built without a review decision."""

    @property
    def needs_review(self) -> bool: ...

    @property
    def reasons(self) -> tuple[ReviewReason, ...]: ...


class IrBlock(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    block_id: str = Field(max_length=64)
    kind: BlockKind
    text: str = Field(repr=False)  # document content
    provenance: Provenance
    confidence: float = Field(ge=0.0, le=1.0)
    reading_index: int = Field(ge=0)
    source: TextSource
    bbox: BBox | None = None
    language: str | None = None
    script: Script | None = None
    needs_review: bool = False

    @model_validator(mode="before")
    @classmethod
    def _provenance_required(cls, data: Any) -> Any:
        # Checked before pydantic reports, for two reasons: the error must name the block rather
        # than echo its text, and "a block without provenance raises" must not depend on how the
        # block was constructed.
        if isinstance(data, Mapping) and data.get("provenance") is None:
            raise ProvenanceMissingError(
                "block is not traceable to a document version",
                block_id=str(data.get("block_id", "<unset>"))[:64],
            )
        return data

    @field_validator("block_id")
    @classmethod
    def _block_id_present(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("block_id must be a non-empty identifier")
        return value

    @field_validator("text")
    @classmethod
    def _text_present(cls, value: str) -> str:
        if not value.strip():
            # FieldInvariantError, not ValueError: a pydantic error would echo the text.
            raise ProvenanceMismatchError("block text must not be empty")
        return value

    @model_validator(mode="after")
    def _block_id_matches_provenance(self) -> Self:
        if self.provenance.block_id != self.block_id:
            raise ProvenanceMismatchError(
                "block_id and provenance.block_id disagree",
                block_id=self.block_id,
                provenance_block_id=self.provenance.block_id,
            )
        return self

    def __repr__(self) -> str:
        return (
            f"IrBlock(block_id={self.block_id!r}, kind={self.kind.value!r}, "
            f"page={self.provenance.page}, confidence={self.confidence}, "
            f"needs_review={self.needs_review}, text_chars={len(self.text)})"
        )

    __str__ = __repr__

    def log_fields(self) -> dict[str, object]:
        return {
            "block_id": self.block_id,
            "document_id": self.provenance.document_id,
            "version_id": self.provenance.version_id,
            "page": self.provenance.page,
            "kind": self.kind.value,
            "confidence": round(self.confidence, 4),
            "needs_review": self.needs_review,
            "text_chars": len(self.text),
        }


class IrPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    page_number: int = Field(ge=1)
    status: PageStatus
    source: TextSource
    confidence: float = Field(ge=0.0, le=1.0)
    needs_review: bool
    review_reasons: tuple[ReviewReason, ...] = ()
    blocks: tuple[IrBlock, ...] = ()
    language: str | None = None
    width: float | None = Field(default=None, gt=0.0)
    height: float | None = Field(default=None, gt=0.0)
    engine_id: str | None = None
    error_code: str | None = None
    duration_ms: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _blocks_belong_to_this_page(self) -> Self:
        seen_ids: set[str] = set()
        seen_order: set[int] = set()
        for block in self.blocks:
            if block.provenance.page != self.page_number:
                raise ProvenanceMismatchError(
                    "block provenance points at another page",
                    page=self.page_number,
                    provenance_page=block.provenance.page,
                    block_id=block.block_id,
                )
            if block.block_id in seen_ids:
                raise ProvenanceMismatchError(
                    "duplicate block_id on a page", page=self.page_number, block_id=block.block_id
                )
            if block.reading_index in seen_order:
                raise ProvenanceMismatchError(
                    "duplicate reading_index on a page",
                    page=self.page_number,
                    reading_index=block.reading_index,
                )
            seen_ids.add(block.block_id)
            seen_order.add(block.reading_index)
        return self

    @model_validator(mode="after")
    def _status_matches_review(self) -> Self:
        # Uncertainty is never hidden: a reviewed page cannot claim the `extracted` status, and
        # a page flagged for review must carry at least one reason.
        if self.needs_review and self.status is PageStatus.EXTRACTED:
            raise ValueError("a page needing review cannot have status 'extracted'")
        if self.needs_review and not self.review_reasons:
            raise ValueError("a page needing review must record at least one reason")
        if self.status is PageStatus.FAILED and not self.error_code:
            raise ValueError("a failed page must carry an error_code")
        return self

    def log_fields(self) -> dict[str, object]:
        return {
            "page": self.page_number,
            "status": self.status.value,
            "source": self.source.value,
            "block_count": len(self.blocks),
            "confidence": round(self.confidence, 4),
            "needs_review": self.needs_review,
            "review_reasons": [reason.value for reason in self.review_reasons],
            "error_code": self.error_code,
            "duration_ms": self.duration_ms,
        }


class SourceRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    object_ref: str = Field(min_length=1, max_length=512)
    checksum: str
    size_bytes: int = Field(ge=0)
    media_type: str | None = None

    @field_validator("object_ref")
    @classmethod
    def _storage_key(cls, value: str) -> str:
        if "://" in value:
            raise ValueError("object_ref must be a storage key, not a URL")
        return value


class DocumentIR(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ir_version: str
    tenant_id: TenantId
    document_id: DocumentId
    version_id: VersionId
    source_hash: str
    sensitivity: Sensitivity
    status: OcrStatus
    created_at: datetime
    source_ref: SourceRef
    pages: tuple[IrPage, ...]
    language: str | None = None
    languages: tuple[str, ...] = ()

    @field_validator("pages")
    @classmethod
    def _pages_present(cls, value: tuple[IrPage, ...]) -> tuple[IrPage, ...]:
        if not value:
            raise ValueError("a Document IR must contain at least one page")
        expected = list(range(1, len(value) + 1))
        if [page.page_number for page in value] != expected:
            raise ValueError("pages must be numbered 1..n in order, with no gaps")
        return value

    @model_validator(mode="after")
    def _every_block_binds_to_this_version(self) -> Self:
        for page in self.pages:
            for block in page.blocks:
                provenance = block.provenance
                if (
                    provenance.document_id != self.document_id
                    or provenance.version_id != self.version_id
                    or provenance.content_hash != self.source_hash
                ):
                    raise ProvenanceMismatchError(
                        "block provenance does not bind to this document version",
                        document_id=self.document_id,
                        version_id=self.version_id,
                        block_id=block.block_id,
                        page=page.page_number,
                    )
        return self

    @model_validator(mode="after")
    def _status_matches_pages(self) -> Self:
        if self.status != derive_status(self.pages):
            raise ValueError("document status disagrees with its pages")
        return self

    @field_validator("source_hash")
    @classmethod
    def _hash_shape(cls, value: str) -> str:
        if not value.startswith("sha256:") or len(value) != 71:
            raise ValueError("source_hash must be 'sha256:<64 hex chars>'")
        return value

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def pages_needing_review(self) -> tuple[int, ...]:
        return tuple(page.page_number for page in self.pages if page.needs_review)

    @property
    def needs_review(self) -> bool:
        return bool(self.pages_needing_review)

    def block_count(self) -> int:
        return sum(len(page.blocks) for page in self.pages)

    def log_fields(self) -> dict[str, object]:
        return {
            "ir_version": self.ir_version,
            "tenant_id": self.tenant_id,
            "document_id": self.document_id,
            "version_id": self.version_id,
            "source_hash": self.source_hash,
            "status": self.status.value,
            "sensitivity": self.sensitivity.value,
            "page_count": self.page_count,
            "block_count": self.block_count(),
            "pages_needing_review": len(self.pages_needing_review),
            "languages": sorted(self.languages),
        }


def derive_status(pages: Sequence[IrPage]) -> OcrStatus:
    """FAILED only when nothing was extracted at all; one doubtful page is NEEDS_REVIEW."""
    if not pages:
        return OcrStatus.FAILED
    if all(page.status is PageStatus.FAILED for page in pages):
        return OcrStatus.FAILED
    if any(page.needs_review or page.status is not PageStatus.EXTRACTED for page in pages):
        return OcrStatus.NEEDS_REVIEW
    return OcrStatus.READY


def build_document_ir(
    *,
    tenant_id: TenantId,
    document_id: DocumentId,
    version_id: VersionId,
    source_hash: str,
    sensitivity: Sensitivity,
    source_ref: SourceRef,
    pages: Sequence[PageDraft],
    assess: Callable[[PageDraft], PageAssessment],
    created_at: datetime,
) -> DocumentIR:
    """Mint provenance for every block and bind the pages into one Document IR.

    `assess` is required: an IR cannot be built without deciding, page by page, whether its text
    is certain enough to present as certain. Block order is the extractor's order, untouched.
    """
    ir_pages: list[IrPage] = []
    languages: set[str] = set()
    for draft in sorted(pages, key=lambda page: page.page_number):
        assessment = assess(draft)
        blocks = tuple(
            IrBlock(
                block_id=make_block_id(draft.page_number, index),
                kind=block.kind,
                text=block.text,  # verbatim: no normalisation, no reordering, no bidi rewriting
                provenance=Provenance(
                    document_id=document_id,
                    version_id=version_id,
                    content_hash=source_hash,
                    page=draft.page_number,
                    block_id=make_block_id(draft.page_number, index),
                ),
                confidence=block.confidence,
                reading_index=index,
                source=draft.source,
                bbox=block.bbox,
                language=block.language or draft.language,
                script=dominant_script(block.text),
                needs_review=assessment.needs_review,
            )
            for index, block in enumerate(draft.blocks)
        )
        if draft.failed:
            status = PageStatus.FAILED
        elif assessment.needs_review:
            status = PageStatus.NEEDS_REVIEW
        else:
            status = PageStatus.EXTRACTED
        if draft.language:
            languages.add(draft.language)
        ir_pages.append(
            IrPage(
                page_number=draft.page_number,
                status=status,
                source=draft.source,
                confidence=draft.effective_confidence,
                needs_review=assessment.needs_review,
                review_reasons=tuple(assessment.reasons),
                blocks=blocks,
                language=draft.language,
                width=draft.width,
                height=draft.height,
                engine_id=draft.engine_id,
                error_code=draft.error_code,
                duration_ms=draft.duration_ms,
            )
        )
    frozen_pages = tuple(ir_pages)
    return DocumentIR(
        ir_version=IR_VERSION,
        tenant_id=tenant_id,
        document_id=document_id,
        version_id=version_id,
        source_hash=source_hash,
        sensitivity=sensitivity,
        status=derive_status(frozen_pages),
        created_at=created_at,
        source_ref=source_ref,
        pages=frozen_pages,
        language=_dominant_language(frozen_pages),
        languages=tuple(sorted(languages)),
    )


def _dominant_language(pages: Sequence[IrPage]) -> str | None:
    counts: dict[str, int] = {}
    for page in pages:
        if page.language:
            counts[page.language] = counts.get(page.language, 0) + 1
    if not counts:
        return None
    return max(sorted(counts), key=lambda language: counts[language])


__all__ = [
    "IR_VERSION",
    "NATIVE_TEXT_CONFIDENCE",
    "BBox",
    "BlockDraft",
    "BlockKind",
    "DocumentIR",
    "IrBlock",
    "IrPage",
    "OcrStatus",
    "PageAssessment",
    "PageDraft",
    "PageStatus",
    "ReviewReason",
    "SourceRef",
    "TextSource",
    "build_document_ir",
    "derive_status",
    "make_block_id",
    "page_confidence",
]

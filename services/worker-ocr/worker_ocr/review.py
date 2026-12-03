"""`needs_review`: the rules that decide when text must not be presented as certain.

Presenting uncertain OCR as certain is the failure mode this product cannot afford, so doubt is
recorded on the page rather than smoothed away. A flagged page keeps its text — reviewers need
something to correct — but it carries the flag and its reasons all the way to the review queue.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from pydantic import BaseModel, ConfigDict, Field

from .ir import BBox, BlockDraft, BlockKind, PageDraft, ReviewReason, TextSource
from .textnorm import letter_count, minor_script_ratio

# Below this many letters a script mix is a bilingual label ("Nom / الاسم"), which is normal in
# French/Arabic administrative forms and must not be flagged.
MIN_LETTERS_FOR_MIXED_SCRIPT = 40

# Block kinds where a heavy script mix is expected and carries no signal.
_BILINGUAL_BY_NATURE = frozenset(
    {BlockKind.TABLE_CELL, BlockKind.HEADER, BlockKind.FOOTER, BlockKind.CAPTION}
)


class ReviewThresholds(BaseModel):
    """Starting values. They are configuration, not truth: the real numbers come from the
    French / Modern Standard Arabic / bilingual benchmark on this VPS."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_page_confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    min_block_confidence: float = Field(default=0.70, ge=0.0, le=1.0)
    max_low_confidence_block_ratio: float = Field(default=0.15, ge=0.0, le=1.0)
    # No tolerance at all below the floor: a block the engine itself scores this low is a guess,
    # and one guess on a page is enough to stop calling that page certain.
    block_confidence_floor: float = Field(default=0.50, ge=0.0, le=1.0)
    mixed_script_minor_ratio: float = Field(default=0.25, ge=0.0, le=1.0)
    max_block_overlap_iou: float = Field(default=0.50, ge=0.0, le=1.0)
    max_overlapping_block_ratio: float = Field(default=0.20, ge=0.0, le=1.0)


class PageReview(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    page_number: int = Field(ge=1)
    needs_review: bool
    reasons: tuple[ReviewReason, ...] = ()
    confidence: float = Field(ge=0.0, le=1.0)

    def log_fields(self) -> dict[str, object]:
        return {
            "page": self.page_number,
            "needs_review": self.needs_review,
            "reasons": [reason.value for reason in self.reasons],
            "confidence": round(self.confidence, 4),
        }


def low_confidence_blocks(
    blocks: Sequence[BlockDraft], *, threshold: float
) -> tuple[BlockDraft, ...]:
    return tuple(block for block in blocks if block.confidence < threshold)


def is_mixed_script_block(block: BlockDraft, *, minor_ratio: float) -> bool:
    """True when a long paragraph mixes scripts heavily.

    A paragraph that is a quarter Arabic and three quarters Latin is usually two columns merged
    by the segmenter, not a sentence. Short labels and table cells are excluded: bilingual
    French/Arabic documents are a target corpus, not an anomaly.
    """
    if block.kind in _BILINGUAL_BY_NATURE:
        return False
    if letter_count(block.text) < MIN_LETTERS_FOR_MIXED_SCRIPT:
        return False
    return minor_script_ratio(block.text) >= minor_ratio


def layout_is_suspicious(draft: PageDraft, *, thresholds: ReviewThresholds) -> bool:
    """Geometry that contradicts a readable page: boxes off the page, or boxes piled on top of
    each other. Both mean the reading order cannot be trusted."""
    boxed: list[BBox] = [block.bbox for block in draft.blocks if block.bbox is not None]
    if len(boxed) < 2:
        return False
    if (
        draft.width
        and draft.height
        and any(not box.within(draft.width, draft.height) for box in boxed)
    ):
        return True
    if len({(box.x0, box.y0, box.x1, box.y1) for box in boxed}) == 1:
        return True
    overlapping = 0
    for index, box in enumerate(boxed):
        if any(box.iou(other) > thresholds.max_block_overlap_iou for other in boxed[index + 1 :]):
            overlapping += 1
    return overlapping / len(boxed) > thresholds.max_overlapping_block_ratio


def assess_page(draft: PageDraft, *, thresholds: ReviewThresholds | None = None) -> PageReview:
    """The single place where a page becomes `needs_review`. Reasons are cumulative."""
    limits = thresholds or ReviewThresholds()
    reasons: list[ReviewReason] = []
    confidence = draft.effective_confidence

    if draft.failed:
        reasons.append(ReviewReason.PAGE_FAILED)
    elif not draft.blocks:
        # Accepted, processed, and nothing came out: that is a result nobody should trust.
        reasons.append(ReviewReason.EMPTY_EXTRACTION)

    if draft.source is TextSource.NATIVE_TEXT_LAYER and not draft.has_text_layer:
        reasons.append(ReviewReason.MISSING_TEXT_LAYER)
    if draft.garbled:
        reasons.append(ReviewReason.GARBLED_TEXT)

    if draft.blocks and confidence < limits.min_page_confidence:
        reasons.append(ReviewReason.LOW_PAGE_CONFIDENCE)
    if draft.blocks:
        low = low_confidence_blocks(draft.blocks, threshold=limits.min_block_confidence)
        below_floor = low_confidence_blocks(draft.blocks, threshold=limits.block_confidence_floor)
        if below_floor or (
            low and len(low) / len(draft.blocks) > limits.max_low_confidence_block_ratio
        ):
            reasons.append(ReviewReason.LOW_BLOCK_CONFIDENCE)
    if any(
        is_mixed_script_block(block, minor_ratio=limits.mixed_script_minor_ratio)
        for block in draft.blocks
    ):
        reasons.append(ReviewReason.MIXED_SCRIPT_BLOCK)
    if layout_is_suspicious(draft, thresholds=limits):
        reasons.append(ReviewReason.SUSPICIOUS_LAYOUT)

    ordered = tuple(dict.fromkeys(reasons))
    return PageReview(
        page_number=draft.page_number,
        needs_review=bool(ordered),
        reasons=ordered,
        confidence=confidence,
    )


def make_assessor(
    thresholds: ReviewThresholds | None = None,
) -> Callable[[PageDraft], PageReview]:
    """Bind thresholds so the IR builder can be handed a single-argument assessor."""
    limits = thresholds or ReviewThresholds()

    def assess(draft: PageDraft) -> PageReview:
        return assess_page(draft, thresholds=limits)

    return assess


def review_summary(reviews: Sequence[PageReview]) -> dict[str, object]:
    """Counts only — the summary that goes into logs and the API callback."""
    counts: dict[str, int] = {}
    for review in reviews:
        for reason in review.reasons:
            counts[reason.value] = counts.get(reason.value, 0) + 1
    flagged = [review.page_number for review in reviews if review.needs_review]
    return {
        "pages_assessed": len(reviews),
        "pages_needing_review": len(flagged),
        "reason_counts": dict(sorted(counts.items())),
    }


__all__ = [
    "MIN_LETTERS_FOR_MIXED_SCRIPT",
    "PageReview",
    "ReviewThresholds",
    "assess_page",
    "is_mixed_script_block",
    "layout_is_suspicious",
    "low_confidence_blocks",
    "make_assessor",
    "review_summary",
]

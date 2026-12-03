"""`needs_review` triggers. Doubt is recorded, never smoothed away."""

from __future__ import annotations

from conftest import (
    ARABIC_TEXT,
    BILINGUAL_LABEL,
    FRENCH_TEXT,
    build_block,
    build_page_draft,
)
from worker_ocr.ir import BBox, BlockKind, ReviewReason, TextSource
from worker_ocr.review import (
    MIN_LETTERS_FOR_MIXED_SCRIPT,
    ReviewThresholds,
    assess_page,
    is_mixed_script_block,
    layout_is_suspicious,
    low_confidence_blocks,
    make_assessor,
    review_summary,
)

THRESHOLDS = ReviewThresholds()


def test_a_confident_page_needs_no_review() -> None:
    review = assess_page(build_page_draft())
    assert not review.needs_review
    assert review.reasons == ()


def test_low_page_confidence_triggers_review() -> None:
    review = assess_page(build_page_draft(confidence=0.4))
    assert review.needs_review
    assert ReviewReason.LOW_PAGE_CONFIDENCE in review.reasons


def test_the_page_confidence_threshold_is_the_boundary() -> None:
    assert not assess_page(build_page_draft(confidence=0.85)).needs_review
    assert assess_page(build_page_draft(confidence=0.849)).needs_review


def test_too_many_doubtful_blocks_trigger_review() -> None:
    blocks = tuple(build_block(confidence=0.95) for _ in range(8)) + (
        build_block(confidence=0.65),
        build_block(confidence=0.65),
    )
    review = assess_page(build_page_draft(blocks=blocks, confidence=0.9))
    assert ReviewReason.LOW_BLOCK_CONFIDENCE in review.reasons


def test_one_slightly_doubtful_block_among_many_stays_within_the_ratio() -> None:
    blocks = tuple(build_block(confidence=0.95) for _ in range(19)) + (
        build_block(confidence=0.65),
    )
    review = assess_page(build_page_draft(blocks=blocks, confidence=0.93))
    assert ReviewReason.LOW_BLOCK_CONFIDENCE not in review.reasons


def test_a_single_block_under_the_floor_triggers_review_whatever_the_ratio() -> None:
    blocks = tuple(build_block(confidence=0.99) for _ in range(49)) + (build_block(confidence=0.3),)
    review = assess_page(build_page_draft(blocks=blocks, confidence=0.97))
    assert ReviewReason.LOW_BLOCK_CONFIDENCE in review.reasons


def test_low_confidence_blocks_are_identified_by_threshold() -> None:
    blocks = (build_block(confidence=0.9), build_block(confidence=0.5))
    assert len(low_confidence_blocks(blocks, threshold=0.7)) == 1


def test_a_failed_page_needs_review() -> None:
    review = assess_page(
        build_page_draft(blocks=(), failed=True, error_code="ocr_page_failed", confidence=0.0)
    )
    assert review.needs_review
    assert ReviewReason.PAGE_FAILED in review.reasons
    assert ReviewReason.EMPTY_EXTRACTION not in review.reasons  # one reason, not two


def test_a_page_that_produced_nothing_needs_review() -> None:
    review = assess_page(build_page_draft(blocks=(), confidence=0.0))
    assert ReviewReason.EMPTY_EXTRACTION in review.reasons


def test_a_native_page_without_a_text_layer_needs_review() -> None:
    review = assess_page(
        build_page_draft(
            source=TextSource.NATIVE_TEXT_LAYER,
            blocks=(),
            confidence=0.0,
            has_text_layer=False,
        )
    )
    assert ReviewReason.MISSING_TEXT_LAYER in review.reasons


def test_a_garbled_text_layer_needs_review() -> None:
    review = assess_page(
        build_page_draft(source=TextSource.NATIVE_TEXT_LAYER, has_text_layer=True, garbled=True)
    )
    assert ReviewReason.GARBLED_TEXT in review.reasons


# --------------------------------------------------------------------- mixed script


def test_a_long_paragraph_mixing_scripts_heavily_is_flagged() -> None:
    mixed = FRENCH_TEXT + " " + ARABIC_TEXT
    review = assess_page(build_page_draft(blocks=(build_block(text=mixed),)))
    assert ReviewReason.MIXED_SCRIPT_BLOCK in review.reasons


def test_a_short_bilingual_label_is_not_flagged() -> None:
    review = assess_page(build_page_draft(blocks=(build_block(text=BILINGUAL_LABEL),)))
    assert ReviewReason.MIXED_SCRIPT_BLOCK not in review.reasons
    assert not review.needs_review


def test_a_bilingual_table_cell_is_not_flagged() -> None:
    long_mixed = FRENCH_TEXT + " " + ARABIC_TEXT
    block = build_block(text=long_mixed, kind=BlockKind.TABLE_CELL)
    assert not is_mixed_script_block(block, minor_ratio=0.25)


def test_a_monolingual_page_in_either_script_is_not_flagged() -> None:
    for text in (FRENCH_TEXT, ARABIC_TEXT):
        review = assess_page(build_page_draft(blocks=(build_block(text=text),)))
        assert ReviewReason.MIXED_SCRIPT_BLOCK not in review.reasons


def test_the_mixed_script_rule_needs_enough_letters() -> None:
    block = build_block(text="Nom " + "ا" * 3)
    assert not is_mixed_script_block(block, minor_ratio=0.1)
    assert MIN_LETTERS_FOR_MIXED_SCRIPT == 40


# ------------------------------------------------------------------ suspicious layout


def test_blocks_outside_the_page_are_suspicious() -> None:
    draft = build_page_draft(
        blocks=(
            build_block(bbox=BBox(x0=0, y0=0, x1=100, y1=50)),
            build_block(bbox=BBox(x0=0, y0=0, x1=9000, y1=50)),
        )
    )
    assert layout_is_suspicious(draft, thresholds=THRESHOLDS)
    assert ReviewReason.SUSPICIOUS_LAYOUT in assess_page(draft).reasons


def test_piled_up_blocks_are_suspicious() -> None:
    box = BBox(x0=10, y0=10, x1=200, y1=100)
    draft = build_page_draft(blocks=(build_block(bbox=box), build_block(bbox=box)))
    assert layout_is_suspicious(draft, thresholds=THRESHOLDS)


def test_heavily_overlapping_blocks_are_suspicious() -> None:
    draft = build_page_draft(
        blocks=(
            build_block(bbox=BBox(x0=0, y0=0, x1=100, y1=100)),
            build_block(bbox=BBox(x0=5, y0=5, x1=105, y1=105)),
            build_block(bbox=BBox(x0=0, y0=200, x1=100, y1=300)),
        )
    )
    assert layout_is_suspicious(draft, thresholds=THRESHOLDS)


def test_a_normal_column_layout_is_not_suspicious() -> None:
    draft = build_page_draft(
        blocks=(
            build_block(bbox=BBox(x0=40, y0=40, x1=280, y1=400)),
            build_block(bbox=BBox(x0=300, y0=40, x1=550, y1=400)),
            build_block(bbox=BBox(x0=40, y0=420, x1=550, y1=800)),
        )
    )
    assert not layout_is_suspicious(draft, thresholds=THRESHOLDS)


def test_a_page_without_coordinates_is_not_suspicious_by_default() -> None:
    # bbox is never invented, and its absence is not evidence of a bad layout.
    draft = build_page_draft(blocks=(build_block(), build_block()))
    assert not layout_is_suspicious(draft, thresholds=THRESHOLDS)


# ------------------------------------------------------------------------ aggregation


def test_reasons_accumulate_without_duplicates() -> None:
    draft = build_page_draft(
        blocks=(
            build_block(text=FRENCH_TEXT + " " + ARABIC_TEXT, confidence=0.2),
            build_block(text=ARABIC_TEXT, confidence=0.2),
        ),
        confidence=0.2,
    )
    review = assess_page(draft)
    assert len(review.reasons) == len(set(review.reasons))
    assert {
        ReviewReason.LOW_PAGE_CONFIDENCE,
        ReviewReason.LOW_BLOCK_CONFIDENCE,
        ReviewReason.MIXED_SCRIPT_BLOCK,
    } <= set(review.reasons)


def test_thresholds_are_configurable() -> None:
    lenient = ReviewThresholds(min_page_confidence=0.1, min_block_confidence=0.1)
    assert not assess_page(build_page_draft(confidence=0.2), thresholds=lenient).needs_review


def test_make_assessor_binds_its_thresholds() -> None:
    assess = make_assessor(ReviewThresholds(min_page_confidence=0.99))
    assert assess(build_page_draft(confidence=0.95)).needs_review


def test_review_summary_is_counts_only() -> None:
    reviews = [
        assess_page(build_page_draft(confidence=0.2)),
        assess_page(build_page_draft(page_number=2)),
    ]
    summary = review_summary(reviews)
    assert summary["pages_assessed"] == 2
    assert summary["pages_needing_review"] == 1
    assert summary["reason_counts"] == {"low_page_confidence": 1}


def test_review_log_fields_are_codes_only() -> None:
    fields = assess_page(build_page_draft(confidence=0.2)).log_fields()
    assert set(fields) == {"page", "needs_review", "reasons", "confidence"}

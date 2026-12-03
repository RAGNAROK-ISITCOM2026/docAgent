"""Native text layer before OCR: cheaper, exact, and chosen page by page."""

from __future__ import annotations

import pytest

from conftest import ARABIC_TEXT, FRENCH_TEXT, FakeNativeSource, build_native_page
from worker_ocr.errors import PageBudgetExceededError
from worker_ocr.ir import BlockKind, TextSource
from worker_ocr.jobs import OcrProfile
from worker_ocr.native import (
    MIN_NATIVE_CHARS,
    NativePageText,
    PageRoute,
    garbled_ratio,
    is_garbled,
    is_usable_text_layer,
    native_drafts,
    plan_extraction,
)

GARBLED = "�������" * 4


def test_a_page_with_a_usable_text_layer_is_not_sent_to_ocr() -> None:
    source = FakeNativeSource([build_native_page()])
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    assert plan.pages_native == (1,)
    assert plan.pages_for_ocr == ()


def test_only_the_pages_without_a_text_layer_go_to_ocr() -> None:
    source = FakeNativeSource(
        [
            build_native_page(page_number=1),
            None,
            build_native_page(page_number=3, text=ARABIC_TEXT),
            build_native_page(page_number=4, text="  "),
        ]
    )
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    assert plan.pages_native == (1, 3)
    assert plan.pages_for_ocr == (2, 4)
    assert plan.unusable_pages == (2, 4)


def test_force_ocr_never_reads_the_text_layer() -> None:
    source = FakeNativeSource([build_native_page(), build_native_page(page_number=2)])
    plan = plan_extraction(source, profile=OcrProfile.FORCE_OCR, max_pages=10)
    assert plan.pages_for_ocr == (1, 2)
    assert source.page_text_calls == []


def test_native_only_never_routes_a_page_to_ocr() -> None:
    source = FakeNativeSource([build_native_page(), None])
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_ONLY, max_pages=10)
    assert plan.pages_for_ocr == ()
    assert plan.pages_native == (1, 2)
    assert plan.unusable_pages == (2,)


def test_a_garbled_text_layer_is_sent_to_ocr_and_recorded() -> None:
    source = FakeNativeSource([build_native_page(text=GARBLED)])
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    assert plan.pages_for_ocr == (1,)
    assert plan.garbled_pages == (1,)


def test_a_document_over_the_page_cap_raises_instead_of_truncating() -> None:
    source = FakeNativeSource([build_native_page(page_number=n + 1) for n in range(12)])
    with pytest.raises(PageBudgetExceededError) as caught:
        plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    assert caught.value.details == {"page_count": 12, "max_pages": 10}


def test_the_cap_boundary_is_inclusive() -> None:
    source = FakeNativeSource([build_native_page(page_number=n + 1) for n in range(10)])
    assert plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10).page_count == 10


@pytest.mark.parametrize(
    ("text", "usable"),
    [
        (FRENCH_TEXT, True),
        (ARABIC_TEXT, True),
        ("", False),
        ("   \n  ", False),
        ("Page 1", False),  # a scanner stamp, not a text layer
        ("1234567890" * 4, False),  # digits only: no letters
        (GARBLED, False),
    ],
)
def test_is_usable_text_layer(text: str, usable: bool) -> None:
    assert is_usable_text_layer(text) is usable


def test_the_minimum_character_count_is_configurable() -> None:
    assert not is_usable_text_layer("Avis", min_chars=MIN_NATIVE_CHARS)
    assert is_usable_text_layer("Avis", min_chars=2)


def test_garbled_ratio_is_zero_for_clean_text() -> None:
    assert garbled_ratio(FRENCH_TEXT) == 0.0
    assert garbled_ratio("") == 0.0
    assert is_garbled(GARBLED)


def test_a_native_page_draft_keeps_the_text_verbatim() -> None:
    draft = build_native_page(text=ARABIC_TEXT).to_page_draft()
    assert draft.source is TextSource.NATIVE_TEXT_LAYER
    assert draft.blocks[0].text == ARABIC_TEXT
    assert draft.blocks[0].kind is BlockKind.PARAGRAPH
    assert draft.has_text_layer


def test_extractor_blocks_are_kept_in_their_own_order() -> None:
    from conftest import build_block

    blocks = (
        build_block(text="الفصل الأول"),
        build_block(text="الفصل الثاني"),
        build_block(text="الفصل الثالث"),
    )
    page = NativePageText(page_number=1, blocks=blocks)
    draft = page.to_page_draft()
    assert [block.text for block in draft.blocks] == [block.text for block in blocks]
    # The page text is derived from the blocks, in the same order.
    assert page.text == "الفصل الأول\nالفصل الثاني\nالفصل الثالث"


def test_an_empty_native_page_produces_no_blocks_and_zero_confidence() -> None:
    draft = NativePageText(page_number=2, text="").to_page_draft()
    assert draft.blocks == ()
    assert draft.confidence == 0.0
    assert not draft.has_text_layer


def test_native_drafts_covers_every_natively_routed_page_in_order() -> None:
    source = FakeNativeSource(
        [build_native_page(page_number=1), None, build_native_page(page_number=3)]
    )
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_ONLY, max_pages=10)
    drafts = native_drafts(plan)
    assert [draft.page_number for draft in drafts] == [1, 2, 3]
    assert drafts[1].failed and drafts[1].error_code == "missing_text_layer"


def test_plan_log_fields_are_counts_only() -> None:
    source = FakeNativeSource([build_native_page(), None])
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    fields = plan.log_fields()
    assert fields == {
        "page_count": 2,
        "pages_native": 1,
        "pages_ocr": 1,
        "pages_unusable_layer": 1,
        "pages_garbled_layer": 0,
    }


def test_a_native_page_repr_never_shows_its_text() -> None:
    page = build_native_page(text=FRENCH_TEXT)
    assert FRENCH_TEXT not in repr(page)
    assert FRENCH_TEXT not in str(page)
    assert "text_chars" in repr(page)


def test_routes_cover_every_page_exactly_once() -> None:
    source = FakeNativeSource([build_native_page(page_number=n + 1) for n in range(5)])
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    assert sorted(plan.routes) == [1, 2, 3, 4, 5]
    assert set(plan.routes.values()) <= {PageRoute.NATIVE, PageRoute.OCR}

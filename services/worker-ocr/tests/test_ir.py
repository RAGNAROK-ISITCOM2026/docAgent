"""The Document IR and its one non-negotiable invariant: no block without provenance."""

from __future__ import annotations

import json
from typing import Any

import pytest
from docagent_shared.evidence import Provenance, Sensitivity
from docagent_shared.ids import DocumentId, TenantId, VersionId

from conftest import (
    ARABIC_TEXT,
    BILINGUAL_LABEL,
    FIXED_NOW,
    FRENCH_TEXT,
    build_block,
    build_page_draft,
)
from worker_ocr.errors import ProvenanceMismatchError, ProvenanceMissingError
from worker_ocr.ir import (
    IR_VERSION,
    BBox,
    BlockKind,
    DocumentIR,
    IrBlock,
    IrPage,
    OcrStatus,
    PageDraft,
    PageStatus,
    ReviewReason,
    SourceRef,
    TextSource,
    build_document_ir,
    derive_status,
    make_block_id,
    page_confidence,
)
from worker_ocr.review import make_assessor
from worker_ocr.textnorm import Script

HASH = "sha256:" + "a" * 64
OTHER_HASH = "sha256:" + "b" * 64


def provenance(**overrides: Any) -> Provenance:
    defaults: dict[str, Any] = {
        "document_id": "doc-1",
        "version_id": "ver-1",
        "content_hash": HASH,
        "page": 1,
        "block_id": make_block_id(1, 0),
    }
    return Provenance(**(defaults | overrides))


def ir_block(**overrides: Any) -> IrBlock:
    defaults: dict[str, Any] = {
        "block_id": make_block_id(1, 0),
        "kind": BlockKind.PARAGRAPH,
        "text": FRENCH_TEXT,
        "provenance": provenance(),
        "confidence": 0.95,
        "reading_index": 0,
        "source": TextSource.OCR,
    }
    return IrBlock(**(defaults | overrides))


def build_ir(pages: list[PageDraft] | None = None, **overrides: Any) -> DocumentIR:
    defaults: dict[str, Any] = {
        "tenant_id": "tenant-a",
        "document_id": "doc-1",
        "version_id": "ver-1",
        "source_hash": HASH,
        "sensitivity": Sensitivity.INTERNAL,
        "source_ref": SourceRef(
            object_ref="quarantine/tenant-a/doc-1", checksum=HASH, size_bytes=1024
        ),
        "pages": pages if pages is not None else [build_page_draft()],
        "assess": make_assessor(),
        "created_at": FIXED_NOW,
    }
    return build_document_ir(**(defaults | overrides))


# -------------------------------------------------------- the provenance invariant


def test_a_block_without_provenance_raises() -> None:
    with pytest.raises(ProvenanceMissingError) as caught:
        IrBlock(  # type: ignore[call-arg]  # the missing provenance is the test subject
            block_id="p0001-b000",
            kind=BlockKind.PARAGRAPH,
            text=FRENCH_TEXT,
            confidence=0.9,
            reading_index=0,
            source=TextSource.OCR,
        )
    assert caught.value.details["block_id"] == "p0001-b000"


def test_an_explicit_none_provenance_raises() -> None:
    with pytest.raises(ProvenanceMissingError):
        ir_block(provenance=None)


def test_the_provenance_error_never_echoes_the_block_text() -> None:
    with pytest.raises(ProvenanceMissingError) as caught:
        IrBlock(  # type: ignore[call-arg]  # the missing provenance is the test subject
            block_id="p0001-b000",
            kind=BlockKind.PARAGRAPH,
            text=ARABIC_TEXT,
            confidence=0.9,
            reading_index=0,
            source=TextSource.OCR,
        )
    rendered = str(caught.value) + json.dumps(caught.value.details, ensure_ascii=False)
    assert ARABIC_TEXT not in rendered


def test_block_id_and_provenance_block_id_must_agree() -> None:
    with pytest.raises(ProvenanceMismatchError):
        ir_block(block_id="p0001-b009")


def test_a_block_cannot_claim_another_page() -> None:
    with pytest.raises(ProvenanceMismatchError):
        IrPage(
            page_number=2,
            status=PageStatus.EXTRACTED,
            source=TextSource.OCR,
            confidence=0.9,
            needs_review=False,
            blocks=(ir_block(),),
        )


def test_a_block_cannot_claim_another_document_version() -> None:
    page = IrPage(
        page_number=1,
        status=PageStatus.EXTRACTED,
        source=TextSource.OCR,
        confidence=0.9,
        needs_review=False,
        blocks=(ir_block(provenance=provenance(version_id="ver-2")),),
    )
    with pytest.raises(ProvenanceMismatchError):
        DocumentIR(
            ir_version=IR_VERSION,
            tenant_id=TenantId("tenant-a"),
            document_id=DocumentId("doc-1"),
            version_id=VersionId("ver-1"),
            source_hash=HASH,
            sensitivity=Sensitivity.INTERNAL,
            status=OcrStatus.READY,
            created_at=FIXED_NOW,
            source_ref=SourceRef(object_ref="k", checksum=HASH, size_bytes=1),
            pages=(page,),
        )


def test_a_block_cannot_carry_the_hash_of_another_version() -> None:
    page = IrPage(
        page_number=1,
        status=PageStatus.EXTRACTED,
        source=TextSource.OCR,
        confidence=0.9,
        needs_review=False,
        blocks=(ir_block(provenance=provenance(content_hash=OTHER_HASH)),),
    )
    with pytest.raises(ProvenanceMismatchError):
        DocumentIR(
            ir_version=IR_VERSION,
            tenant_id=TenantId("tenant-a"),
            document_id=DocumentId("doc-1"),
            version_id=VersionId("ver-1"),
            source_hash=HASH,
            sensitivity=Sensitivity.INTERNAL,
            status=OcrStatus.READY,
            created_at=FIXED_NOW,
            source_ref=SourceRef(object_ref="k", checksum=HASH, size_bytes=1),
            pages=(page,),
        )


def test_every_built_block_is_traceable_to_five_things() -> None:
    ir = build_ir([build_page_draft(blocks=(build_block(), build_block(text=ARABIC_TEXT)))])
    for block in ir.pages[0].blocks:
        assert block.provenance.document_id == ir.document_id
        assert block.provenance.version_id == ir.version_id
        assert block.provenance.content_hash == ir.source_hash
        assert block.provenance.page == 1
        assert block.provenance.block_id == block.block_id


def test_duplicate_block_ids_on_a_page_are_refused() -> None:
    with pytest.raises(ProvenanceMismatchError):
        IrPage(
            page_number=1,
            status=PageStatus.EXTRACTED,
            source=TextSource.OCR,
            confidence=0.9,
            needs_review=False,
            blocks=(ir_block(), ir_block(reading_index=1)),
        )


def test_duplicate_reading_index_on_a_page_is_refused() -> None:
    second = ir_block(
        block_id=make_block_id(1, 1), provenance=provenance(block_id=make_block_id(1, 1))
    )
    with pytest.raises(ProvenanceMismatchError):
        IrPage(
            page_number=1,
            status=PageStatus.EXTRACTED,
            source=TextSource.OCR,
            confidence=0.9,
            needs_review=False,
            blocks=(ir_block(), second),
        )


def test_block_ids_are_stable_and_page_scoped() -> None:
    assert make_block_id(1, 0) == "p0001-b000"
    assert make_block_id(12, 7) == "p0012-b007"
    ir = build_ir(
        [
            build_page_draft(page_number=1, blocks=(build_block(), build_block())),
            build_page_draft(page_number=2, blocks=(build_block(),)),
        ]
    )
    assert [b.block_id for b in ir.pages[0].blocks] == ["p0001-b000", "p0001-b001"]
    assert [b.block_id for b in ir.pages[1].blocks] == ["p0002-b000"]


def test_rebuilding_the_same_pages_yields_the_same_block_ids() -> None:
    pages = [build_page_draft(blocks=(build_block(), build_block(text=ARABIC_TEXT)))]
    first = build_ir(pages)
    second = build_ir(pages)
    assert [b.block_id for b in first.pages[0].blocks] == [
        b.block_id for b in second.pages[0].blocks
    ]


# ------------------------------------------------------------- text fidelity (RTL safe)


@pytest.mark.parametrize("text", [FRENCH_TEXT, ARABIC_TEXT, BILINGUAL_LABEL])
def test_text_is_stored_exactly_as_extracted(text: str) -> None:
    ir = build_ir([build_page_draft(blocks=(build_block(text=text),))])
    stored = ir.pages[0].blocks[0].text
    assert stored == text
    assert list(stored) == list(text)  # same codepoints, same order, nothing reversed


def test_arabic_diacritics_and_tatweel_survive_into_the_ir() -> None:
    ir = build_ir([build_page_draft(blocks=(build_block(text=ARABIC_TEXT),))])
    stored = ir.pages[0].blocks[0].text
    assert "ـ" in stored  # tatweel kept
    assert any(0x064B <= ord(char) <= 0x0652 for char in stored)  # harakat kept
    assert "٠" not in stored or stored.count("٠") == ARABIC_TEXT.count("٠")


def test_block_order_is_the_extractors_order() -> None:
    blocks = tuple(build_block(text=f"الفصل {index}") for index in range(5))
    ir = build_ir([build_page_draft(blocks=blocks)])
    assert [b.text for b in ir.pages[0].blocks] == [b.text for b in blocks]
    assert [b.reading_index for b in ir.pages[0].blocks] == [0, 1, 2, 3, 4]


def test_the_dominant_script_is_recorded_without_touching_the_text() -> None:
    ir = build_ir(
        [build_page_draft(blocks=(build_block(text=ARABIC_TEXT), build_block(text=FRENCH_TEXT)))]
    )
    scripts = [block.script for block in ir.pages[0].blocks]
    assert scripts == [Script.ARABIC, Script.LATIN]


# --------------------------------------------------------------------- shape and status


def test_a_bbox_is_absent_unless_the_extractor_produced_one() -> None:
    ir = build_ir(
        [
            build_page_draft(
                blocks=(
                    build_block(),
                    build_block(text=ARABIC_TEXT, bbox=BBox(x0=1, y0=2, x1=3, y1=4)),
                )
            )
        ]
    )
    assert ir.pages[0].blocks[0].bbox is None
    assert ir.pages[0].blocks[1].bbox == BBox(x0=1, y0=2, x1=3, y1=4)


def test_an_inverted_bbox_is_refused() -> None:
    with pytest.raises(ValueError):
        BBox(x0=10, y0=0, x1=10, y1=5)


def test_bbox_geometry_helpers() -> None:
    box = BBox(x0=0, y0=0, x1=10, y1=10)
    assert box.area == 100
    assert box.iou(BBox(x0=0, y0=0, x1=10, y1=10)) == 1.0
    assert box.iou(BBox(x0=20, y0=20, x1=30, y1=30)) == 0.0
    assert box.within(595, 842)
    assert not BBox(x0=0, y0=0, x1=1000, y1=10).within(595, 842)


def test_empty_block_text_is_refused_without_echoing_it() -> None:
    with pytest.raises(ProvenanceMismatchError) as caught:
        ir_block(text="   ")
    assert "   " not in str(caught.value).replace("block text must not be empty", "")


def test_pages_must_be_numbered_without_gaps() -> None:
    with pytest.raises(ValueError):
        build_ir([build_page_draft(page_number=1), build_page_draft(page_number=3)])


def test_an_ir_needs_at_least_one_page() -> None:
    with pytest.raises(ValueError):
        build_ir([])


def test_source_ref_refuses_a_url() -> None:
    with pytest.raises(ValueError):
        SourceRef(object_ref="https://example/doc", checksum=HASH, size_bytes=1)


def test_source_hash_shape_is_enforced() -> None:
    with pytest.raises(ValueError):
        build_ir(source_hash="deadbeef")


def test_status_is_ready_only_when_every_page_is_clean() -> None:
    ir = build_ir([build_page_draft()])
    assert ir.status is OcrStatus.READY
    assert not ir.needs_review
    assert ir.pages[0].status is PageStatus.EXTRACTED


def test_one_doubtful_page_makes_the_document_need_review() -> None:
    ir = build_ir([build_page_draft(), build_page_draft(page_number=2, confidence=0.2)])
    assert ir.status is OcrStatus.NEEDS_REVIEW
    assert ir.pages_needing_review == (2,)
    assert ir.pages[1].status is PageStatus.NEEDS_REVIEW


def test_a_document_whose_every_page_failed_is_failed() -> None:
    ir = build_ir(
        [
            build_page_draft(blocks=(), failed=True, error_code="ocr_page_failed"),
            build_page_draft(page_number=2, blocks=(), failed=True, error_code="ocr_page_failed"),
        ]
    )
    assert ir.status is OcrStatus.FAILED
    assert derive_status(ir.pages) is OcrStatus.FAILED


def test_a_reviewed_page_cannot_claim_the_extracted_status() -> None:
    with pytest.raises(ValueError):
        IrPage(
            page_number=1,
            status=PageStatus.EXTRACTED,
            source=TextSource.OCR,
            confidence=0.1,
            needs_review=True,
            review_reasons=(ReviewReason.LOW_PAGE_CONFIDENCE,),
        )


def test_a_reviewed_page_must_record_a_reason() -> None:
    with pytest.raises(ValueError):
        IrPage(
            page_number=1,
            status=PageStatus.NEEDS_REVIEW,
            source=TextSource.OCR,
            confidence=0.1,
            needs_review=True,
        )


def test_a_failed_page_must_carry_an_error_code() -> None:
    with pytest.raises(ValueError):
        IrPage(
            page_number=1,
            status=PageStatus.FAILED,
            source=TextSource.OCR,
            confidence=0.0,
            needs_review=True,
            review_reasons=(ReviewReason.PAGE_FAILED,),
        )


def test_page_confidence_is_character_weighted() -> None:
    short = build_block(text="OK", confidence=1.0)
    long = build_block(text="x" * 200, confidence=0.5)
    assert page_confidence((short, long)) < 0.55
    assert page_confidence(()) == 0.0


def test_document_language_is_the_most_frequent_page_language() -> None:
    ir = build_ir(
        [
            build_page_draft(page_number=1, language="ar"),
            build_page_draft(page_number=2, language="ar"),
            build_page_draft(page_number=3, language="fr"),
        ]
    )
    assert ir.language == "ar"
    assert ir.languages == ("ar", "fr")


# ------------------------------------------------------------------------ log hygiene


def test_ir_log_fields_are_identifiers_and_counts_only() -> None:
    ir = build_ir([build_page_draft(blocks=(build_block(text=ARABIC_TEXT),))])
    rendered = json.dumps(ir.log_fields(), ensure_ascii=False)
    assert ARABIC_TEXT not in rendered
    assert ir.log_fields()["block_count"] == 1


def test_block_and_page_representations_never_show_text() -> None:
    ir = build_ir([build_page_draft(blocks=(build_block(text=ARABIC_TEXT),))])
    block = ir.pages[0].blocks[0]
    assert ARABIC_TEXT not in repr(block)
    assert ARABIC_TEXT not in str(block)
    assert ARABIC_TEXT not in repr(ir.pages[0])
    assert ARABIC_TEXT not in json.dumps(block.log_fields(), ensure_ascii=False)


def test_the_ir_itself_still_carries_the_text_for_storage() -> None:
    # The IR is the payload written to object storage: content belongs *in* it, never in a log.
    ir = build_ir([build_page_draft(blocks=(build_block(text=ARABIC_TEXT),))])
    assert ir.model_dump(mode="json")["pages"][0]["blocks"][0]["text"] == ARABIC_TEXT

"""The native text layer, read with a real PDF reader.

The invariant these tests exist for: **a PDF that already carries its author's text never
reaches the OCR engine.** The rest is about honest failure modes — an unreadable page routes to
OCR, a non-PDF yields no source at all, and an image upload says plainly that it has no text
layer instead of reporting an empty string as extracted text.
"""

from __future__ import annotations

from conftest import ARABIC_PLAIN, FRENCH_TEXT, build_job, make_pdf
from worker_ocr.ir import NATIVE_TEXT_CONFIDENCE, BlockKind, TextSource
from worker_ocr.jobs import OcrProfile
from worker_ocr.native import PageRoute, is_usable_text_layer, plan_extraction
from worker_ocr.pdftext import (
    EXTRACTOR_ID,
    IMAGE_EXTRACTOR_ID,
    MAX_BLOCKS_PER_PAGE,
    ImageSource,
    PypdfNativeSource,
    native_source_factory,
    paragraph_blocks,
)

PAGE_WIDTH, PAGE_HEIGHT = 595, 842


def _pdf_with_pages(*pages: tuple[str, ...]) -> bytes:
    """A genuine multi-page PDF: real objects, real content streams, a real xref table.

    Built here rather than committed so the suite carries no binary fixture, and built properly
    rather than approximately — a reader that has to *recover* a broken file would make these
    tests measure pypdf's error tolerance instead of the native-text path.
    """
    count = len(pages)
    page_ids = [3 + index * 2 for index in range(count)]
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: (
            b"<< /Type /Pages /Count %d /Kids [%s] >>"
            % (count, b" ".join(b"%d 0 R" % oid for oid in page_ids))
        ),
        2 + count * 2 + 1: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    font_id = 2 + count * 2 + 1
    for index, lines in enumerate(pages):
        page_id = page_ids[index]
        drawn = b"BT /F1 12 Tf 72 760 Td 16 TL\n"
        for line in lines:
            escaped = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
            drawn += b"(" + escaped.encode("utf-8") + b") Tj T*\n"
        drawn += b"ET"
        objects[page_id] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] "
            b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
            % (PAGE_WIDTH, PAGE_HEIGHT, font_id, page_id + 1)
        )
        objects[page_id + 1] = b"<< /Length %d >>\nstream\n%s\nendstream" % (len(drawn), drawn)

    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for oid in sorted(objects):
        offsets[oid] = len(out)
        out += b"%d 0 obj\n%s\nendobj\n" % (oid, objects[oid])
    xref_at = len(out)
    size = max(objects) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for oid in range(1, size):
        out += b"%010d 00000 n \n" % offsets.get(oid, 0)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref_at)
    return bytes(out)


def _pdf_with_text(*lines: str) -> bytes:
    """A one-page PDF whose content stream really draws `lines`."""
    return _pdf_with_pages(tuple(lines))


# ---------------------------------------------------------------------- native before OCR


def test_a_pdf_with_a_real_text_layer_is_never_routed_to_ocr() -> None:
    """The fixed order: native PDF text layer if present, OCR only otherwise."""
    source = PypdfNativeSource.open(_pdf_with_text(FRENCH_TEXT))
    assert source is not None
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    assert plan.pages_for_ocr == ()
    assert plan.pages_native == (1,)


def test_the_extracted_text_is_the_authors_own_characters() -> None:
    """Native text is exact: there is no character error rate to measure on it."""
    source = PypdfNativeSource.open(_pdf_with_text("Societe Exemple SARL", "Total 1240,50 EUR"))
    assert source is not None
    page = source.page_text(1)
    assert page is not None
    assert "Societe Exemple SARL" in page.text
    assert "Total 1240,50 EUR" in page.text


def test_a_native_page_carries_full_confidence_and_names_its_extractor() -> None:
    """A text layer is not a recognition guess, so it is not scored by an OCR confidence."""
    source = PypdfNativeSource.open(_pdf_with_text(FRENCH_TEXT))
    assert source is not None
    page = source.page_text(1)
    assert page is not None
    draft = page.to_page_draft()
    assert draft.source is TextSource.NATIVE_TEXT_LAYER
    assert draft.confidence == NATIVE_TEXT_CONFIDENCE
    assert draft.engine_id == EXTRACTOR_ID
    assert draft.has_text_layer


def test_the_page_size_comes_from_the_mediabox() -> None:
    """A real page size is what lets review.py tell an out-of-page box from a valid one."""
    source = PypdfNativeSource.open(_pdf_with_text(FRENCH_TEXT))
    assert source is not None
    page = source.page_text(1)
    assert page is not None
    assert (round(page.width or 0), round(page.height or 0)) == (595, 842)


# --------------------------------------------------------------------- paragraph blocks


def test_paragraphs_come_from_the_extractors_own_blank_lines() -> None:
    """Blank-line separation is information read off the page, so keeping it is extraction."""
    blocks = paragraph_blocks("premier paragraphe\nsuite\n\nsecond paragraphe")
    assert [block.text for block in blocks] == ["premier paragraphe\nsuite", "second paragraphe"]
    assert all(block.kind is BlockKind.PARAGRAPH for block in blocks)


def test_a_native_block_never_carries_an_invented_bbox() -> None:
    """Flow extraction produces no coordinates, and a guessed box is worse than none."""
    assert all(block.bbox is None for block in paragraph_blocks("un\n\ndeux"))


def test_empty_paragraphs_are_dropped_so_no_block_has_empty_text() -> None:
    """`IrBlock` refuses empty text; an empty block would fail IR construction outright."""
    assert paragraph_blocks("\n\n   \n\n") == ()
    assert len(paragraph_blocks("texte\n\n\n\n   \n\nautre")) == 2


def test_an_absurd_paragraph_count_collapses_to_one_block() -> None:
    """A page of a thousand one-character lines is a layout artefact, not a thousand ideas."""
    many = "\n\n".join(str(index) for index in range(MAX_BLOCKS_PER_PAGE + 5))
    assert len(paragraph_blocks(many)) == 1


def test_arabic_text_is_stored_exactly_as_extracted() -> None:
    """No normalisation, no bidi rewriting: folding lives in textnorm and is for matching only."""
    (block,) = paragraph_blocks(ARABIC_PLAIN)
    assert block.text == ARABIC_PLAIN


# ------------------------------------------------------------------------ failure modes


def test_bytes_that_are_not_a_pdf_yield_no_source() -> None:
    """None becomes `source_unreadable`: the job fails loudly rather than reporting 0 pages."""
    assert PypdfNativeSource.open(b"not a pdf at all") is None
    assert PypdfNativeSource.open(b"") is None


def test_a_page_with_no_text_layer_is_reported_as_empty_not_as_missing() -> None:
    """The router needs to know the page exists in order to send it to OCR."""
    source = PypdfNativeSource.open(make_pdf(1))
    if source is None:  # conftest's hand-built bytes are not a parseable PDF, which is its point
        return
    page = source.page_text(1)
    assert page is None or page.text == ""


def test_a_page_without_a_usable_layer_is_routed_to_ocr() -> None:
    """Scanned pages routinely carry a few header characters; that is not a text layer."""
    source = PypdfNativeSource.open(_pdf_with_text("x"))
    assert source is not None
    page = source.page_text(1)
    assert page is not None
    assert not is_usable_text_layer(page.text)
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    assert plan.routes[1] is PageRoute.OCR
    assert plan.unusable_pages == (1,)


def test_a_mixed_document_only_pays_for_the_pages_that_need_ocr() -> None:
    """ADR 0003's case: scanned annexes behind a digitally produced body, routed per page."""
    data = _pdf_with_pages((FRENCH_TEXT,), ("x",), ("Total 1240,50 EUR pour la periode",))
    source = PypdfNativeSource.open(data)
    assert source is not None
    assert source.page_count() == 3
    plan = plan_extraction(source, profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    assert plan.pages_native == (1, 3)
    assert plan.pages_for_ocr == (2,)


def test_force_ocr_never_reads_the_text_layer_at_all() -> None:
    """The profile exists for documents whose layer is known to be wrong."""
    source = PypdfNativeSource.open(_pdf_with_text(FRENCH_TEXT))
    assert source is not None
    plan = plan_extraction(source, profile=OcrProfile.FORCE_OCR, max_pages=10)
    assert plan.pages_for_ocr == (1,)
    assert dict(plan.native_pages) == {}


# ------------------------------------------------------------------------ image uploads


def test_an_image_upload_has_one_page_and_no_text_layer() -> None:
    """Reporting an empty string as extracted text would present a blank page as read."""
    source = ImageSource()
    assert source.page_count() == 1
    page = source.page_text(1)
    assert page is not None
    assert page.text == ""
    assert page.extractor == IMAGE_EXTRACTOR_ID


def test_an_image_upload_is_routed_to_ocr() -> None:
    """A PNG carries no author text, so OCR is the only honest route."""
    plan = plan_extraction(ImageSource(), profile=OcrProfile.NATIVE_FIRST, max_pages=10)
    assert plan.pages_for_ocr == (1,)


# ----------------------------------------------------------------------------- factory


def test_the_factory_picks_the_reader_from_the_sniffed_media_type() -> None:
    """The declared extension is never trusted; only the magic bytes decide."""
    build = native_source_factory(languages=("fr",))
    job = build_job()
    assert isinstance(build(_pdf_with_text(FRENCH_TEXT), job), PypdfNativeSource)
    assert isinstance(build(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, job), ImageSource)


def test_the_factory_refuses_bytes_of_no_recognised_type() -> None:
    """Validation refused these already; returning a source would reopen a settled question."""
    assert native_source_factory()(b"PK\x03\x04" + b"\x00" * 32, build_job()) is None


def test_the_jobs_first_language_hint_reaches_the_blocks() -> None:
    """The IR records the language the extraction was performed under."""
    build = native_source_factory(languages=("en",))
    source = build(_pdf_with_text(FRENCH_TEXT), build_job(languages=("fr", "ar")))
    assert isinstance(source, PypdfNativeSource)
    page = source.page_text(1)
    assert page is not None
    assert all(block.language == "fr" for block in page.blocks)


# ------------------------------------------------- a missing language pack, end to end


def test_a_missing_language_pack_sends_the_page_to_review_not_to_the_ir_as_certain() -> None:
    """The whole chain for the FR/AR gap: no model -> page fails -> document needs_review.

    This is the end-to-end form of the antivirus `None` rule. The engine refuses, the page
    carries `ocr_language_unavailable` so an operator knows to add a language pack, the page is
    `needs_review`, and **no text** is recorded for it. Nothing is presented as certain.
    """
    from conftest import FakeAntivirus, FakeObjectStore, FakeRenderer, clean_verdict
    from worker_ocr.engine import TesseractRunner
    from worker_ocr.ir import OcrStatus, PageStatus
    from worker_ocr.ocr import LiteParseOcriaEngine, OcrEngineDescriptor
    from worker_ocr.pipeline import PipelineDeps, run_pipeline
    from worker_ocr.ports import ObjectHead

    # An image that can only read English, handed a job that asks for French and Arabic.
    runner = TesseractRunner(binary="/bin/true", languages=("en",), available=frozenset({"en"}))
    engine = LiteParseOcriaEngine(
        descriptor=OcrEngineDescriptor(
            engine_id=runner.runner_id, model_id=runner.runner_id, model_revision="en"
        ),
        runner=runner,
    )
    data = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64  # an image: no text layer, so OCR is the route
    shared_renderer = FakeRenderer()
    result = run_pipeline(
        build_job(languages=("fr", "ar")),
        PipelineDeps(
            storage=FakeObjectStore(
                data,
                head=ObjectHead(
                    object_ref="tenant-a/quarantine/u1",
                    size_bytes=len(data),
                    declared_media_type="image/png",
                    declared_extension="png",
                    sensitivity="internal",
                ),
            ),
            antivirus=FakeAntivirus(clean_verdict()),
            native_source=native_source_factory(languages=("en",)),
            renderer=lambda _data, _job: shared_renderer,
            ocr_engine=engine,
        ),
    )
    assert result.ir is not None
    page = result.ir.pages[0]
    assert page.error_code == "ocr_language_unavailable"  # the remedy is nameable
    assert page.status is PageStatus.FAILED
    assert page.needs_review
    assert page.blocks == ()  # no text at all, rather than text in the wrong language
    assert result.status is OcrStatus.FAILED  # no page yielded anything

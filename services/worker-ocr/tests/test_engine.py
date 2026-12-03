"""The CPU recogniser and the page renderer: absence is detected, a bad page fails loudly.

No real OCR binary is invoked here. The report parser is exercised on recorded TSV, and
detection is exercised against paths that do not exist — which is the case that matters most,
because an image missing the binary must refuse rather than return empty pages.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ARABIC_PLAIN, FRENCH_TEXT, make_pdf
from worker_ocr.engine import (
    DEFAULT_RENDER_DPI,
    LANGUAGES_ENV,
    MAX_RENDER_PIXELS,
    OCR_BINARY_ENV,
    PAGE_TIMEOUT_ENV,
    RENDER_BINARY_ENV,
    RENDER_DPI_ENV,
    ScratchPageRenderer,
    TesseractRunner,
    detect_render_binary,
    page_timeout,
    parse_tesseract_tsv,
    png_dimensions,
    render_dpi,
    renderer_factory,
)
from worker_ocr.errors import OcrEngineUnavailableError, OcrLanguageUnavailableError
from worker_ocr.ir import BlockKind
from worker_ocr.jobs import OcrJob
from worker_ocr.ocr import RenderBackend

_HEADER = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
)


def _tsv(*rows: str) -> str:
    return "\n".join((_HEADER, *rows))


# --------------------------------------------------------------------------- report parsing


def test_words_are_grouped_into_the_recognisers_own_paragraphs() -> None:
    """Paragraph structure comes from the binary's block/par columns, not from this package."""
    report = _tsv(
        "5\t1\t1\t1\t1\t1\t100\t200\t50\t20\t95\tProces",
        "5\t1\t1\t1\t1\t2\t160\t200\t30\t20\t95\tverbal",
        "5\t1\t2\t1\t1\t1\t100\t400\t40\t20\t40\tTotal",
    )
    blocks = tuple(parse_tesseract_tsv(report))
    assert [block.text for block in blocks] == ["Proces verbal", "Total"]
    assert all(block.kind is BlockKind.PARAGRAPH for block in blocks)


def test_reading_order_is_the_recognisers_own_and_is_never_re_sorted() -> None:
    """RTL text is already in logical order; re-sorting it would corrupt an Arabic page."""
    first, second = ARABIC_PLAIN.split()[0], ARABIC_PLAIN.split()[1]
    report = _tsv(
        f"5\t1\t2\t1\t1\t1\t400\t100\t60\t20\t90\t{first}",
        f"5\t1\t1\t1\t1\t1\t100\t300\t60\t20\t90\t{second}",
    )
    # Block 2 was emitted first, so it stays first: position on the page decides nothing.
    assert [block.text for block in parse_tesseract_tsv(report)] == [first, second]


def test_block_confidence_is_character_weighted() -> None:
    """A long doubtful word must not be outweighed by a short confident one."""
    report = _tsv(
        "5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t100\tab",
        "5\t1\t1\t1\t1\t2\t20\t0\t10\t10\t50\tcdefghij",
    )
    (block,) = tuple(parse_tesseract_tsv(report))
    # (2 chars x 1.00 + 8 chars x 0.50) / 10 chars
    assert block.confidence == pytest.approx(0.60)


def test_the_bbox_is_the_union_of_the_words_boxes() -> None:
    """A box is reported only from coordinates the recogniser actually produced."""
    report = _tsv(
        "5\t1\t1\t1\t1\t1\t100\t200\t50\t20\t90\tun",
        "5\t1\t1\t1\t1\t2\t160\t210\t30\t25\t90\tdeux",
    )
    (block,) = tuple(parse_tesseract_tsv(report))
    assert block.bbox is not None
    assert (block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1) == (100, 200, 190, 235)


def test_non_word_rows_and_negative_confidence_rows_are_ignored() -> None:
    """Only level-5 word rows carry text; the structural rows report conf -1."""
    report = _tsv(
        "1\t1\t0\t0\t0\t0\t0\t0\t1240\t1754\t-1\t",
        "4\t1\t1\t1\t1\t0\t100\t200\t90\t20\t-1\t",
        "5\t1\t1\t1\t1\t1\t100\t200\t50\t20\t-1\tghost",
        "5\t1\t1\t1\t1\t2\t160\t200\t30\t20\t88\treal",
    )
    assert [block.text for block in parse_tesseract_tsv(report)] == ["real"]


def test_a_report_with_no_word_yields_no_block() -> None:
    """The caller turns this into a failed page, never into a blank extracted page."""
    assert tuple(parse_tesseract_tsv(_tsv("1\t1\t0\t0\t0\t0\t0\t0\t10\t10\t-1\t"))) == ()


def test_a_malformed_row_is_skipped_rather_than_failing_the_page() -> None:
    """One unparsable line must not discard the words that did parse."""
    word = FRENCH_TEXT.split()[0]
    report = _tsv(
        "not\ta\tnumber\tat\tall\tx\ty\tz\tw\th\tc\tt",
        f"5\t1\t1\t1\t1\t1\t100\t200\t50\t20\t88\t{word}",
    )
    assert [block.text for block in parse_tesseract_tsv(report)] == [word]


def test_the_language_tag_is_recorded_on_every_block() -> None:
    """The IR records the language the recogniser was actually told to use."""
    (block,) = tuple(
        parse_tesseract_tsv(_tsv("5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t90\tmot"), language="fr")
    )
    assert block.language == "fr"


# -------------------------------------------------------------------------------- detection


def test_an_absent_recogniser_binary_is_detected_rather_than_assumed() -> None:
    """None is the honest answer; the composition root turns it into a startup refusal."""
    assert TesseractRunner.detect({OCR_BINARY_ENV: "/nonexistent/bin/recogniser"}) is None


def test_an_absent_renderer_binary_is_detected() -> None:
    """A recogniser with no way to turn page N into an image is not a recogniser."""
    assert detect_render_binary({RENDER_BINARY_ENV: "/nonexistent/bin/renderer"}) is None


def test_a_language_without_a_model_is_refused_at_construction() -> None:
    """Fail at startup, not on page 180 of a tenant's document."""
    with pytest.raises(OcrEngineUnavailableError) as caught:
        TesseractRunner(binary="/bin/true", languages=("fr", "ar"), available=frozenset({"fr"}))
    assert caught.value.details["languages"] == ["ar"]


def test_an_unmapped_language_tag_is_refused_rather_than_guessed() -> None:
    """Guessing a model is how an Arabic page gets read with a French recogniser."""
    with pytest.raises(OcrEngineUnavailableError) as caught:
        TesseractRunner.detect({OCR_BINARY_ENV: "/bin/true", LANGUAGES_ENV: "zz"})
    assert caught.value.details["env_var"] == LANGUAGES_ENV


def test_job_language_hints_are_narrowed_to_the_installed_models() -> None:
    """A queue message may narrow the operator's language set to what this image can serve."""
    runner = TesseractRunner(
        binary="/bin/true", languages=("fr",), available=frozenset({"fr", "en"})
    )
    assert runner.resolve_languages(("en", "de")) == ("en",)


def test_a_job_naming_no_language_gets_the_operators_configured_set() -> None:
    """Asking for nothing is not asking for something else; __init__ proved these installed."""
    runner = TesseractRunner(
        binary="/bin/true", languages=("fr",), available=frozenset({"fr", "en"})
    )
    assert runner.resolve_languages(()) == ("fr",)


def test_a_named_language_is_never_substituted_by_another() -> None:
    """The antivirus `None` rule, applied to language: no model, no recognition.

    French read with an English model is the dangerous case precisely because it does NOT look
    wrong — same script, fluent output, high confidence, every accent mangled. It would sail
    past the confidence floor and enter the IR as certain text. So the page fails instead.
    """
    runner = TesseractRunner(binary="/bin/true", languages=("en",), available=frozenset({"en"}))
    with pytest.raises(OcrLanguageUnavailableError) as caught:
        runner.resolve_languages(("fr",))
    assert caught.value.code == "ocr_language_unavailable"
    assert caught.value.details["languages"] == ["fr"]


def test_an_arabic_job_on_a_latin_only_image_refuses_rather_than_transliterates() -> None:
    """The platform is French and Arabic; a missing `ar` model must be visible, not guessed."""
    runner = TesseractRunner(binary="/bin/true", languages=("en",), available=frozenset({"en"}))
    with pytest.raises(OcrLanguageUnavailableError) as caught:
        runner.resolve_languages(("ar", "fr"))
    assert caught.value.details["languages"] == ["ar", "fr"]


def test_no_configured_language_is_refused() -> None:
    """An engine with no language is an engine that cannot read anything."""
    with pytest.raises(OcrEngineUnavailableError):
        TesseractRunner(binary="/bin/true", languages=(), available=frozenset({"fr"}))


# ------------------------------------------------------------------------------ caps and dpi


def test_render_dpi_outside_the_page_image_bounds_is_refused() -> None:
    """Below 72 recognition collapses; above 600 a single page fills the scratch tmpfs."""
    assert render_dpi({}) == DEFAULT_RENDER_DPI
    assert render_dpi({RENDER_DPI_ENV: "150"}) == 150
    for bad in ("71", "601", "abc"):
        with pytest.raises(OcrEngineUnavailableError) as caught:
            render_dpi({RENDER_DPI_ENV: bad})
        assert caught.value.details["env_var"] == RENDER_DPI_ENV


def test_a_non_positive_page_timeout_is_refused() -> None:
    """A per-page cap of zero would mean every page times out silently."""
    assert page_timeout({PAGE_TIMEOUT_ENV: "30"}) == 30.0
    for bad in ("0", "-1", "soon"):
        with pytest.raises(OcrEngineUnavailableError):
            page_timeout({PAGE_TIMEOUT_ENV: bad})


def test_the_per_page_pixel_cap_leaves_room_for_a_real_page() -> None:
    """A 300-DPI A4 render is ~8.7 Mpx, so the cap bounds a page bomb without refusing A4."""
    assert MAX_RENDER_PIXELS > 8_700_000


# -------------------------------------------------------------------------------- rendering


def test_png_dimensions_are_read_from_the_header_without_an_image_library(
    tmp_path: Path,
) -> None:
    """24 bytes, so a page size is known without decoding a tenant's image."""
    png = tmp_path / "page.png"
    png.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + (13).to_bytes(4, "big")
        + b"IHDR"
        + (2480).to_bytes(4, "big")
        + (3508).to_bytes(4, "big")
    )
    assert png_dimensions(png) == (2480, 3508)


def test_a_non_png_reports_no_dimensions_rather_than_inventing_them(tmp_path: Path) -> None:
    """An invented page size would make review.py's out-of-page check meaningless."""
    other = tmp_path / "page.bin"
    other.write_bytes(b"\x00" * 64)
    assert png_dimensions(other) == (None, None)
    assert png_dimensions(tmp_path / "absent.png") == (None, None)


def test_an_image_upload_is_handed_over_as_it_lies_and_is_never_re_encoded(
    tmp_path: Path,
) -> None:
    """Re-encoding a scan before recognition loses the detail the recogniser needs."""
    source = tmp_path / "source.img"
    source.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    renderer = ScratchPageRenderer(
        source=source, scratch=tmp_path, binary=None, backend=RenderBackend.IMAGE_FILE
    )
    ref = renderer.render(1)
    assert ref.local_path == str(source)
    assert ref.backend is RenderBackend.IMAGE_FILE


def test_a_pdf_page_cannot_be_rendered_without_a_renderer_binary(tmp_path: Path) -> None:
    """Loud refusal: the pipeline turns it into a failed page, not an empty one."""
    renderer = ScratchPageRenderer(source=tmp_path / "source.pdf", scratch=tmp_path, binary=None)
    with pytest.raises(OcrEngineUnavailableError) as caught:
        renderer.render(1)
    assert caught.value.details["env_var"] == RENDER_BINARY_ENV


def test_closing_a_renderer_destroys_every_temporary_file_of_the_job(tmp_path: Path) -> None:
    """Worker temporary files are destroyed at job end, including on the failure paths."""
    scratch = tmp_path / "job-scratch"
    scratch.mkdir()
    (scratch / "source.pdf").write_bytes(b"%PDF-1.7\n")
    (scratch / "page-0001.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    renderer = ScratchPageRenderer(source=scratch / "source.pdf", scratch=scratch, binary=None)
    renderer.close()
    assert not scratch.exists()
    renderer.close()  # idempotent: teardown runs in a finally and may run twice


def test_each_job_renders_into_its_own_private_directory(tmp_path: Path, job: OcrJob) -> None:
    """One job must not be able to read another job's page image out of shared scratch."""
    build = renderer_factory(scratch_dir=tmp_path, binary=None)
    first, second = build(make_pdf(1), job), build(make_pdf(1), job)
    assert first is not None and second is not None
    directories = {path.parent for path in (Path(first._source), Path(second._source))}
    assert len(directories) == 2  # the isolation IS the invariant under test
    first.close()
    second.close()


def test_the_factory_refuses_bytes_that_are_not_a_supported_media_type(
    tmp_path: Path, job: OcrJob
) -> None:
    """Validation refused these already; the renderer does not reopen the question."""
    build = renderer_factory(scratch_dir=tmp_path, binary=None)
    assert build(b"PK\x03\x04" + b"\x00" * 32, job) is None

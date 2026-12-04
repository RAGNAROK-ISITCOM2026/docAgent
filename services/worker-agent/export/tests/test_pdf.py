"""PDF renderer: real deterministic PDF bytes for Latin script, honest refusal for Arabic."""

from __future__ import annotations

import pytest

from export.errors import ExportBudgetError, RendererUnavailableError
from export.model import ExportFormat, ExportLimits
from export.renderers.pdf import (
    LINES_PER_PAGE,
    EmbeddedFontPdfEngine,
    LatinPdfEngine,
    PdfEnginePort,
    layout_lines,
    paginate,
    render_pdf,
)
from export.tests.factories import (
    ARABIC_TEXT,
    FRENCH_TEXT,
    INJECTION_TEXT,
    cited_section,
    document,
    prov,
    unsupported_section,
)


class CapturingEngine:
    """Pure-Python PdfEnginePort fake: records the laid-out pages instead of writing a file."""

    name = "capturing"

    def __init__(self, *, rtl_ok: bool = True) -> None:
        self.rtl_ok = rtl_ok
        self.pages: list[list[str]] = []

    def supports(self, *, rtl: bool) -> bool:
        return self.rtl_ok or not rtl

    def write(self, pages: object) -> bytes:
        self.pages = [list(page) for page in pages]  # type: ignore[attr-defined]
        return b"%PDF-fake\n"


def test_both_shipped_engines_satisfy_the_port() -> None:
    assert isinstance(LatinPdfEngine(), PdfEnginePort)
    assert isinstance(EmbeddedFontPdfEngine(), PdfEnginePort)
    assert isinstance(CapturingEngine(), PdfEnginePort)


def test_default_engine_writes_a_real_pdf_header_and_trailer() -> None:
    artifact = render_pdf(document(cited_section("s1", text=FRENCH_TEXT), locale="fr"))
    assert artifact.format is ExportFormat.PDF
    assert artifact.media_type == "application/pdf"
    assert artifact.content.startswith(b"%PDF-1.4")
    assert artifact.content.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in artifact.content
    assert b"startxref" in artifact.content
    assert artifact.page_count >= 1


def test_xref_offsets_point_at_their_objects() -> None:
    payload = render_pdf(document(cited_section("s1"))).content
    start = int(payload.split(b"startxref")[1].split(b"%%EOF")[0].strip())
    table = payload[start:].split(b"\n")
    # First entry is the free head; the next one must be object 1.
    first_offset = int(table[3].split()[0])
    assert payload[first_offset:].startswith(b"1 0 obj")


def test_rendering_is_byte_identical_across_runs() -> None:
    doc = document(cited_section("s1", text=FRENCH_TEXT), unsupported_section("s2"), locale="fr")
    assert render_pdf(doc).content == render_pdf(doc).content


def test_no_creation_date_or_file_id_is_embedded() -> None:
    payload = render_pdf(document(cited_section("s1"))).content
    assert b"/CreationDate" not in payload
    assert b"/ID" not in payload


def test_french_accents_survive_the_winansi_encoding() -> None:
    payload = render_pdf(document(cited_section("s1", text=FRENCH_TEXT), locale="fr")).content
    assert "créances".encode("cp1252") in payload


def test_parentheses_and_backslashes_in_a_passage_are_escaped() -> None:
    payload = render_pdf(document(cited_section("s1", text=r"a) Tj (b \c"))).content
    assert rb"a\) Tj \(b \\c" in payload


def test_an_injection_payload_stays_inside_one_pdf_string() -> None:
    payload = render_pdf(document(cited_section("s1", text=INJECTION_TEXT))).content
    assert b"alert(1)" not in payload  # the parentheses are escaped, so the literal differs
    assert rb"alert\(1\)" in payload


def test_arabic_refuses_explicitly_and_names_the_missing_capability() -> None:
    doc = document(cited_section("s1", text=ARABIC_TEXT), locale="ar")
    with pytest.raises(RendererUnavailableError) as excinfo:
        render_pdf(doc)
    assert excinfo.value.code == "export_renderer_unavailable"
    assert excinfo.value.details["required_capability"] == "font_embedding_bidi_shaping"
    assert excinfo.value.details["available_alternative"] == "docx"


def test_arabic_in_a_latin_locale_still_refuses_rather_than_mangling_the_text() -> None:
    doc = document(cited_section("s1", text=ARABIC_TEXT), locale="fr")
    with pytest.raises(RendererUnavailableError) as excinfo:
        render_pdf(doc)
    assert excinfo.value.details["encoding"] == "cp1252"


def test_the_unimplemented_engine_says_so_instead_of_producing_a_file() -> None:
    with pytest.raises(RendererUnavailableError) as excinfo:
        EmbeddedFontPdfEngine().write([["a line"]])
    assert excinfo.value.details["engine"] == "embedded_font"


def test_an_injected_engine_receives_laid_out_lines_and_nothing_else() -> None:
    engine = CapturingEngine()
    doc = document(cited_section("s1", text=ARABIC_TEXT), locale="ar")
    artifact = render_pdf(doc, engine=engine)
    assert artifact.content == b"%PDF-fake\n"
    flat = " ".join(line for page in engine.pages for line in page)
    assert ARABIC_TEXT in flat
    assert "[1]" in flat


def test_an_engine_that_refuses_the_direction_fails_before_layout() -> None:
    engine = CapturingEngine(rtl_ok=False)
    with pytest.raises(RendererUnavailableError):
        render_pdf(document(cited_section("s1"), locale="ar"), engine=engine)
    assert engine.pages == []


def test_every_citation_reaches_the_layout_as_a_resolvable_reference() -> None:
    doc = document(cited_section("s1", provenances=(prov(page=7, block="b-7"),)))
    flat = " ".join(layout_lines(doc, limits=ExportLimits()))
    assert "p.7" in flat and "#b-7" in flat and "doc-1" in flat


def test_page_bound_fails_the_export_rather_than_cutting_pages() -> None:
    with pytest.raises(ExportBudgetError) as excinfo:
        paginate(["line"] * (LINES_PER_PAGE * 3), limits=ExportLimits(max_pages=2))
    assert excinfo.value.details["max_pages"] == 2


def test_long_lines_are_wrapped_within_the_declared_width() -> None:
    doc = document(cited_section("s1", text="word " * 200))
    lines = layout_lines(doc, limits=ExportLimits(max_line_chars=40))
    assert lines and max(len(line) for line in lines) <= 40


def test_byte_bound_fails_the_export() -> None:
    with pytest.raises(ExportBudgetError) as excinfo:
        render_pdf(document(cited_section("s1")), limits=ExportLimits(max_bytes=64))
    assert excinfo.value.details["format"] == "pdf"

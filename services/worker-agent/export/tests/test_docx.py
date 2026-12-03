"""DOCX renderer: a valid deterministic OOXML package, RTL marking and XML inertness."""

from __future__ import annotations

import io
import zipfile

import pytest

from export.errors import CitationResolutionError, ExportBudgetError
from export.model import ExportFormat, ExportLimits
from export.renderers.docx import DOCX_MEDIA_TYPE, docx_parts, render_docx, xml_text
from export.tests.factories import (
    ARABIC_TEXT,
    FRENCH_TEXT,
    INJECTION_TEXT,
    cited_section,
    document,
    prov,
    unsupported_section,
)


def _document_xml(payload: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return archive.read("word/document.xml").decode("utf-8")


def test_produces_a_readable_zip_with_the_required_ooxml_parts() -> None:
    artifact = render_docx(document(cited_section("s1")))
    assert artifact.format is ExportFormat.DOCX
    assert artifact.media_type == DOCX_MEDIA_TYPE
    assert set(docx_parts(artifact.content)) == {
        "[Content_Types].xml",
        "_rels/.rels",
        "word/document.xml",
    }


def test_document_xml_is_well_formed() -> None:
    from xml.etree import ElementTree

    doc = document(cited_section("s1"), unsupported_section("s2"))
    xml = _document_xml(render_docx(doc).content)
    ElementTree.fromstring(xml)  # raises on malformed XML


def test_rendering_is_byte_identical_across_runs() -> None:
    doc = document(cited_section("s1", text=FRENCH_TEXT))
    assert render_docx(doc).content == render_docx(doc).content


def test_zip_entries_carry_a_fixed_timestamp_so_bytes_do_not_drift() -> None:
    payload = render_docx(document(cited_section("s1"))).content
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert {info.date_time for info in archive.infolist()} == {(1980, 1, 1, 0, 0, 0)}


def test_no_docprops_part_is_written_because_it_would_carry_a_creation_date() -> None:
    parts = docx_parts(render_docx(document(cited_section("s1"))).content)
    assert not any(name.startswith("docProps") for name in parts)


def test_every_citation_appears_as_a_resolvable_reference_line() -> None:
    doc = document(cited_section("s1", provenances=(prov(page=4, block="b-4"),)))
    xml = _document_xml(render_docx(doc).content)
    assert "doc-1" in xml and "ver-1" in xml and "p.4" in xml and "#b-4" in xml


def test_an_unsupported_section_is_present_and_carries_no_reference() -> None:
    doc = document(cited_section("s1"), unsupported_section("s2"))
    xml = _document_xml(render_docx(doc).content)
    assert "report.section.s2.title" in xml
    assert "report.section.no_evidence" in xml


def test_markup_in_a_passage_cannot_become_xml() -> None:
    xml = _document_xml(render_docx(document(cited_section("s1", text=INJECTION_TEXT))).content)
    assert "<script>" not in xml
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in xml


def test_xml_text_escapes_the_five_dangerous_characters() -> None:
    assert xml_text('<a href="x">&</a>') == "&lt;a href=&quot;x&quot;&gt;&amp;&lt;/a&gt;"


def test_xml_text_drops_characters_xml_cannot_carry() -> None:
    assert xml_text("a\x00b\x08c") == "abc"


def test_arabic_text_is_carried_and_the_paragraph_is_marked_rtl() -> None:
    doc = document(cited_section("s1", text=ARABIC_TEXT), locale="ar")
    xml = _document_xml(render_docx(doc).content)
    assert ARABIC_TEXT in xml
    assert "<w:bidi/>" in xml and "<w:rtl/>" in xml


def test_a_latin_document_is_not_marked_rtl() -> None:
    doc = document(cited_section("s1", text=FRENCH_TEXT), locale="fr")
    xml = _document_xml(render_docx(doc).content)
    assert "<w:rtl/>" not in xml


def test_bilingual_content_keeps_both_scripts() -> None:
    doc = document(
        cited_section("s1", text=FRENCH_TEXT, provenances=(prov(block="b-fr"),)),
        cited_section("s2", text=ARABIC_TEXT, provenances=(prov(block="b-ar"),)),
        locale="ar",
    )
    xml = _document_xml(render_docx(doc).content)
    assert ARABIC_TEXT in xml and "Rapport financier annuel" in xml


def test_byte_bound_fails_the_export() -> None:
    with pytest.raises(ExportBudgetError) as excinfo:
        render_docx(document(cited_section("s1")), limits=ExportLimits(max_bytes=128))
    assert excinfo.value.details["format"] == "docx"


def test_an_uncited_section_is_refused_before_a_byte_is_written() -> None:
    doc = document(cited_section("s1"))
    broken = doc.model_copy(
        update={"sections": (doc.sections[0].model_copy(update={"citations": ()}),)}
    )
    with pytest.raises(CitationResolutionError):
        render_docx(broken)

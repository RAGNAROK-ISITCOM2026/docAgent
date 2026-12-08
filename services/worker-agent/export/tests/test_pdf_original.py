"""Theme `original`: the source's own pages, a note on each cited page, the report appended.

The source PDFs are built here with pypdf, so no fixture file and no document content is committed.
"""

from __future__ import annotations

import builtins
import io
import logging
import zlib
from typing import Any

import pytest

from export.errors import CitationResolutionError, ExportBudgetError, RendererUnavailableError
from export.model import ExportLimits
from export.renderers.pdf_original import SourceDocument, note_text, render_original_pdf
from export.tests.factories import FRENCH_TEXT, cited_section, document, prov

pypdf = pytest.importorskip("pypdf", reason="pypdf (the `pdf` extra) is not installed here")


def _engine_problem() -> str | None:
    try:
        import weasyprint  # type: ignore[import-untyped]  # noqa: F401
    except (ImportError, OSError) as exc:
        return f"WeasyPrint or its native libraries are unavailable here ({type(exc).__name__})"
    return None


_SKIP_REASON = _engine_problem()
needs_engine = pytest.mark.skipif(_SKIP_REASON is not None, reason=_SKIP_REASON or "")


def _source_pdf(pages: int = 3) -> bytes:
    writer = pypdf.PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _source(content: bytes | None = None, **ids: str) -> SourceDocument:
    return SourceDocument(
        document_id=ids.get("document_id", "doc-1"),
        version_id=ids.get("version_id", "ver-1"),
        content=_source_pdf() if content is None else content,
    )


def _cited_on(*pages: int, doc: str = "doc-1") -> Any:
    provenances = tuple(prov(doc=doc, page=page, block=f"b-{page}") for page in pages)
    return document(cited_section("findings", text=FRENCH_TEXT, provenances=provenances))


def _annotations(reader: Any, index: int) -> list[Any]:
    return [item.get_object() for item in reader.pages[index].get("/Annots") or ()]


@needs_engine
def test_the_source_pages_come_first_and_the_report_is_appended() -> None:
    artifact = render_original_pdf(_cited_on(1, 3), _source())

    reader = pypdf.PdfReader(io.BytesIO(artifact.content))
    appendix_pages = artifact.page_count - 3
    assert appendix_pages >= 1
    assert len(reader.pages) == artifact.page_count == 3 + appendix_pages
    assert "Findings" in reader.pages[3].extract_text()  # the classique appendix


@needs_engine
def test_every_cited_page_carries_a_visible_note_and_uncited_pages_none() -> None:
    artifact = render_original_pdf(_cited_on(1, 3), _source())

    reader = pypdf.PdfReader(io.BytesIO(artifact.content))
    first, second, third = (_annotations(reader, index) for index in range(3))
    assert [a["/Subtype"] for a in first] == ["/FreeText"]
    assert first[0]["/Contents"] == "DocAgent: [1] #b-1"
    assert second == []
    assert third[0]["/Contents"] == "DocAgent: [2] #b-3"


@needs_engine
def test_a_citation_into_another_document_is_not_stamped_on_this_one() -> None:
    doc = document(
        cited_section(
            "findings",
            text=FRENCH_TEXT,
            provenances=(prov(page=1), prov(doc="doc-2", page=2, block="other")),
        )
    )
    artifact = render_original_pdf(doc, _source())
    reader = pypdf.PdfReader(io.BytesIO(artifact.content))
    assert _annotations(reader, 1) == []


@needs_engine
def test_the_original_render_is_stable() -> None:
    # Same pages, same text, same notes on the same pages. Not byte identity: the appendix is
    # WeasyPrint output, whose object order varied between two renders on the CI runner.
    doc, source = _cited_on(2), _source()
    first = pypdf.PdfReader(io.BytesIO(render_original_pdf(doc, source).content))
    second = pypdf.PdfReader(io.BytesIO(render_original_pdf(doc, source).content))
    assert [p.extract_text() for p in first.pages] == [p.extract_text() for p in second.pages]
    for index in range(len(first.pages)):
        notes = [(a.get("/Subtype"), a.get("/Contents")) for a in _annotations(first, index)]
        again = [(a.get("/Subtype"), a.get("/Contents")) for a in _annotations(second, index)]
        assert notes == again


def test_an_image_upload_is_refused_naming_classique() -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    with pytest.raises(RendererUnavailableError) as caught:
        render_original_pdf(_cited_on(1), _source(png))
    assert caught.value.details["reason"] == "source_not_pdf"
    assert caught.value.details["available_alternative"] == "classique"


def test_an_unreadable_pdf_is_refused_without_quoting_it() -> None:
    with pytest.raises(RendererUnavailableError) as caught:
        render_original_pdf(_cited_on(1), _source(b"%PDF-1.7\nnot really a pdf"))
    assert caught.value.details["reason"] == "source_unreadable"
    assert "not really" not in str(caught.value)


def test_an_encrypted_pdf_is_refused() -> None:
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.encrypt("owner-only")
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(RendererUnavailableError) as caught:
        render_original_pdf(_cited_on(1), _source(buffer.getvalue()))
    assert caught.value.details["reason"] == "source_encrypted"


def test_a_citation_past_the_last_page_is_refused_not_guessed() -> None:
    with pytest.raises(CitationResolutionError) as caught:
        render_original_pdf(_cited_on(9), _source())
    assert caught.value.details["page"] == 9


@needs_engine
def test_the_page_bound_covers_source_and_appendix_together() -> None:
    long_report = document(
        cited_section("findings", text="word " * 600, provenances=(prov(page=1),)),
        *(cited_section(f"s{i}", text="word " * 600) for i in range(4)),
    )
    with pytest.raises(ExportBudgetError):
        render_original_pdf(long_report, _source(_source_pdf(2)), limits=ExportLimits(max_pages=3))


def test_a_source_with_too_many_pages_is_refused_before_any_page_is_copied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    appended: list[object] = []
    real_append = pypdf.PdfWriter.append

    def recording_append(self: Any, *args: Any, **kwargs: Any) -> Any:
        appended.append(args)
        return real_append(self, *args, **kwargs)

    monkeypatch.setattr(pypdf.PdfWriter, "append", recording_append)
    with pytest.raises(RendererUnavailableError) as caught:
        render_original_pdf(_cited_on(1), _source(_source_pdf(5)), limits=ExportLimits(max_pages=5))
    assert caught.value.details["reason"] == "source_too_many_pages"
    assert caught.value.details["available_alternative"] == "classique"
    assert appended == []


def test_a_decompression_bomb_is_refused_with_a_typed_reason() -> None:
    inflated = zlib.compress(b"\0" * (20 * 1024 * 1024), 9)  # 20 MiB from ~20 KiB
    head = b"%PDF-1.5\n"
    body = (
        b"1 0 obj\n<< /Type /XRef /Size 2 /W [1 1 1] /Root 2 0 R /Filter /FlateDecode "
        b"/Length %d >>\nstream\n" % len(inflated) + inflated + b"\nendstream\nendobj\n"
    )
    bomb = head + body + b"startxref\n%d\n%%%%EOF\n" % len(head)
    with pytest.raises(RendererUnavailableError) as caught:
        render_original_pdf(_cited_on(1), _source(bomb))
    assert caught.value.details["reason"] == "source_decompression_limit"


def _hostile_source() -> bytes:
    """A link to a URI, a JavaScript open action, a page action, an attachment, a form widget."""
    from pypdf.annotations import Link
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject

    writer = pypdf.PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=595, height=842)
    writer.add_annotation(0, Link(rect=(10, 10, 100, 40), url="https://evil.example/beacon"))
    script = DictionaryObject(
        {
            NameObject("/S"): NameObject("/JavaScript"),
            NameObject("/JS"): TextStringObject("app.alert(1)"),
        }
    )
    writer.root_object[NameObject("/OpenAction")] = writer._add_object(script)
    writer.pages[0][NameObject("/AA")] = DictionaryObject({NameObject("/O"): script})
    writer.add_attachment("payload.txt", b"ATTACHED-BYTES-9921")
    attachment = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): NameObject("/FileAttachment"),
            NameObject("/Rect"): ArrayObject([]),
        }
    )
    widget = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): NameObject("/Widget"),
            NameObject("/FT"): NameObject("/Tx"),
            NameObject("/T"): TextStringObject("field"),
            NameObject("/Rect"): ArrayObject([]),
        }
    )
    page_two = writer.pages[1]
    page_two[NameObject("/Annots")] = ArrayObject(
        [writer._add_object(attachment), writer._add_object(widget)]
    )
    writer.root_object[NameObject("/AcroForm")] = DictionaryObject(
        {NameObject("/Fields"): ArrayObject([page_two["/Annots"][1]])}
    )
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@needs_engine
def test_active_content_from_the_upload_does_not_reach_the_export() -> None:
    artifact = render_original_pdf(_cited_on(1, 2), _source(_hostile_source()))

    reader = pypdf.PdfReader(io.BytesIO(artifact.content))
    root = reader.trailer["/Root"]
    for key in ("/OpenAction", "/AA", "/AcroForm", "/Names"):
        assert key not in root, key
    for page in reader.pages:
        assert "/AA" not in page
        for annotation in _annotations(reader, reader.pages.index(page)):
            assert annotation["/Subtype"] == "/FreeText"  # only our citation notes remain
            assert "/A" not in annotation
    assert b"evil.example" not in artifact.content
    assert b"app.alert" not in artifact.content
    assert b"ATTACHED-BYTES-9921" not in artifact.content
    # Our notes survived the strip.
    assert _annotations(reader, 0)[0]["/Contents"] == "DocAgent: [1] #b-1"


@needs_engine
def test_values_parsed_from_a_hostile_upload_reach_no_log(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """pypdf logs "AcroForm /Fields is not an array: <value>" with the value from the file."""
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject

    canary = "CANARY-LOG-LEAK-7731"
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.root_object[NameObject("/AcroForm")] = DictionaryObject(
        {NameObject("/Fields"): TextStringObject(canary)}
    )
    buffer = io.BytesIO()
    writer.write(buffer)

    with caplog.at_level(logging.DEBUG):
        render_original_pdf(_cited_on(1), _source(buffer.getvalue()))

    captured = capsys.readouterr()
    assert canary not in caplog.text
    assert canary not in captured.out and canary not in captured.err


def test_a_missing_toolkit_refuses_naming_classique(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def no_pypdf(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "pypdf" or name.startswith("pypdf."):
            raise ImportError("no pypdf")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pypdf)
    with pytest.raises(RendererUnavailableError) as caught:
        render_original_pdf(_cited_on(1), _source(b"%PDF-1.7"))
    assert caught.value.details["reason"] == "engine_unavailable"


def test_the_note_and_the_repr_carry_identifiers_only() -> None:
    doc = _cited_on(1)
    assert note_text(doc.citations) == "DocAgent: [1] #b-1"
    source = _source(b"%PDF-secret-bytes")
    assert "secret" not in repr(source) and "byte_size=17" in str(source)

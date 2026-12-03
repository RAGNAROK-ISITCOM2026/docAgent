"""PDF export behind an engine port, with a pure-Python engine and an honest unimplemented one.

`services/worker-agent/pyproject.toml` declares `pydantic` and `docagent-shared` and nothing
else — there is no reportlab, no fpdf, no weasyprint in this unit, and installing one is a
capacity decision for the 8 GB VPS, not a renderer's. So PDF is a port:

* `LatinPdfEngine` is real and complete for Latin-script text (French included). It writes PDF
  1.4 by hand with the base-14 Helvetica font, which every reader has, so nothing is embedded.
  It is deterministic: no `/CreationDate`, no `/ID`, no font subsetting.
* `EmbeddedFontPdfEngine` is the clearly-named adapter for Modern Standard Arabic and bilingual
  RTL output. Arabic needs an embedded font plus bidi reordering and Arabic shaping, none of
  which the standard library can do, so it raises instead of pretending. DOCX is the shipped
  path for Arabic today.

`LatinPdfEngine` refuses text it cannot encode rather than substituting a question mark: a
silently mangled citation is worse than a failed export.
"""

from __future__ import annotations

import textwrap
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from docagent_shared.report import SectionStatus

from ..errors import ExportBudgetError, RendererUnavailableError
from ..model import ExportDocument, ExportFormat, ExportLimits
from .common import RenderedArtifact, assert_document_cited, assert_within_bytes

PDF_MEDIA_TYPE = "application/pdf"

PAGE_WIDTH = 595  # A4 at 72 dpi, integers so the content stream has no float formatting
PAGE_HEIGHT = 842
MARGIN_X = 40
TOP_Y = 800
FONT_SIZE = 9
LEADING = 14
LINES_PER_PAGE = 52

# WinAnsiEncoding is what the base-14 fonts are declared with here; it covers French accents.
_TEXT_ENCODING = "cp1252"


@runtime_checkable
class PdfEnginePort(Protocol):
    """Turn already-laid-out plain text lines into PDF bytes. No ACL, no clock, no evidence."""

    name: str

    def supports(self, *, rtl: bool) -> bool: ...

    def write(self, pages: Sequence[Sequence[str]]) -> bytes: ...


def _escape_pdf_string(text: str) -> bytes:
    """A PDF literal string ends at an unbalanced `)`; escaping is what keeps a passage inert."""
    try:
        raw = text.encode(_TEXT_ENCODING)
    except UnicodeEncodeError as exc:
        raise RendererUnavailableError(
            "text is not representable in the engine's font encoding",
            engine="latin",
            encoding=_TEXT_ENCODING,
            required_capability="embedded_font_pdf_engine",
        ) from exc
    out = bytearray()
    for byte in raw:
        if byte in (0x28, 0x29, 0x5C):  # ( ) \
            out.append(0x5C)
        out.append(byte)
    return bytes(out)


class LatinPdfEngine:
    """Hand-written PDF 1.4, base-14 Helvetica, deterministic bytes, Latin script only."""

    name = "latin"

    def supports(self, *, rtl: bool) -> bool:
        return not rtl

    def write(self, pages: Sequence[Sequence[str]]) -> bytes:
        if not pages:
            raise RendererUnavailableError("a PDF needs at least one page", engine=self.name)
        streams = [self._content_stream(lines) for lines in pages]
        page_object_ids = [4 + index * 2 for index in range(len(pages))]

        objects: list[bytes] = []
        kids = " ".join(f"{oid} 0 R" for oid in page_object_ids)
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        objects.append(
            f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode("ascii")
        )
        objects.append(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
            b"/Encoding /WinAnsiEncoding >>"
        )
        for index, stream in enumerate(streams):
            content_id = page_object_ids[index] + 1
            objects.append(
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
                    f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
                ).encode("ascii")
            )
            objects.append(
                f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
                + stream
                + b"\nendstream"
            )

        out = bytearray(b"%PDF-1.4\n")
        offsets: list[int] = []
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
        xref_offset = len(out)
        out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
        out += b"0000000000 65535 f \n"
        for offset in offsets:
            out += f"{offset:010d} 00000 n \n".encode("ascii")
        # No /ID and no /CreationDate: both would make two identical exports differ.
        out += (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
        return bytes(out)

    def _content_stream(self, lines: Sequence[str]) -> bytes:
        out = bytearray(
            f"BT\n/F1 {FONT_SIZE} Tf\n{LEADING} TL\n{MARGIN_X} {TOP_Y} Td\n".encode("ascii")
        )
        for line in lines:
            out += b"(" + _escape_pdf_string(line) + b") Tj\nT*\n"
        out += b"ET"
        return bytes(out)


class EmbeddedFontPdfEngine:
    """Not implemented. Arabic and bilingual RTL PDF need a font embedder, a bidi algorithm and
    an Arabic shaper; none is available in this unit and none may be installed here."""

    name = "embedded_font"

    def supports(self, *, rtl: bool) -> bool:
        return False

    def write(self, pages: Sequence[Sequence[str]]) -> bytes:
        raise RendererUnavailableError(
            "embedded-font PDF engine is not implemented in this deployment",
            engine=self.name,
            page_count=len(pages),
            required_capability="font_embedding_bidi_shaping",
            available_alternative=ExportFormat.DOCX.value,
        )


def layout_lines(document: ExportDocument, *, limits: ExportLimits) -> list[str]:
    """Flatten the document into wrapped plain-text lines. Markers stay attached to their text."""
    lines: list[str] = [document.template_id, f"structure_id: {document.structure_id}", ""]
    for section in document.sections:
        lines.append(section.title_key)
        lines.append(f"status: {section.status.value}")
        for body_line in section.body_lines:
            lines.extend(
                textwrap.wrap(
                    body_line,
                    width=limits.max_line_chars,
                    break_long_words=True,
                    break_on_hyphens=False,
                )
                or [""]
            )
        if section.status is not SectionStatus.UNSUPPORTED:
            for citation in section.citations:
                lines.extend(
                    textwrap.wrap(citation.reference(), width=limits.max_line_chars) or [""]
                )
        lines.append("")
    return lines


def paginate(lines: Sequence[str], *, limits: ExportLimits) -> list[list[str]]:
    pages = [
        list(lines[start : start + LINES_PER_PAGE])
        for start in range(0, len(lines), LINES_PER_PAGE)
    ]
    pages = pages or [[""]]
    if len(pages) > limits.max_pages:
        raise ExportBudgetError(
            "page count exceeds the export bound",
            format=ExportFormat.PDF.value,
            page_count=len(pages),
            max_pages=limits.max_pages,
        )
    return pages


def render_pdf(
    document: ExportDocument,
    *,
    limits: ExportLimits | None = None,
    engine: PdfEnginePort | None = None,
) -> RenderedArtifact:
    """Deterministic PDF bytes from the injected engine; an unsupported script fails explicitly."""
    bounds = limits or ExportLimits()
    assert_document_cited(document)
    active: PdfEnginePort = engine if engine is not None else LatinPdfEngine()
    if not active.supports(rtl=document.rtl):
        raise RendererUnavailableError(
            "no PDF engine in this deployment supports the document's script direction",
            engine=active.name,
            locale=document.locale,
            rtl=document.rtl,
            required_capability="font_embedding_bidi_shaping",
            available_alternative=ExportFormat.DOCX.value,
        )
    pages = paginate(layout_lines(document, limits=bounds), limits=bounds)
    payload = assert_within_bytes(active.write(pages), limits=bounds, fmt=ExportFormat.PDF)
    return RenderedArtifact(
        format=ExportFormat.PDF,
        media_type=PDF_MEDIA_TYPE,
        content=payload,
        page_count=len(pages),
    )


__all__ = [
    "LINES_PER_PAGE",
    "PDF_MEDIA_TYPE",
    "EmbeddedFontPdfEngine",
    "LatinPdfEngine",
    "PdfEnginePort",
    "layout_lines",
    "paginate",
    "render_pdf",
]

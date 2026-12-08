"""Theme `original`: the uploaded PDF's own pages, annotated where they are cited, then the report.

The source pages are copied unchanged — their content streams are never rewritten — and each page
a citation points at receives one visible annotation listing the citations on it. The report
follows as appended pages rendered in the `classique` theme, so every claim still carries its
reference and the review proof.

**Why a page-level note and not a highlight box.** A highlight needs the cited block's rectangle.
`ExportCitation` carries (document, version, hash, page, block) and no coordinates, and the
Document IR's bounding boxes are not part of what `/internal/v1/exports/{id}/result` returns.
Inventing a rectangle would point a reader at the wrong text, so the note names the blocks and
the page instead. Adding block rectangles is a contract change on that route, not a renderer one.

Fails closed on every source problem: not a PDF, encrypted, unreadable, too many pages, a stream
that decompresses past the limit, or a citation whose page the source does not have. Each is a
typed `RendererUnavailableError` / `CitationResolutionError` naming `classique` as the
alternative, never a document with invented pages.

The upload is hostile input to a parser, so three more rules hold here:

* **Bounded before copied.** The page count is checked against `ExportLimits.max_pages` (minus
  the one page the appendix needs at least) before a single page is appended, and every pypdf
  decompression output is capped at `DECOMPRESSION_LIMIT_BYTES` for the whole parse-and-write.
* **No active content leaves.** Links, widgets, attachments, multimedia, page and catalog actions,
  forms and the names tree are stripped (`pdf_sanitize`) before the citation notes are added.
* **Nothing from the file reaches a log.** pypdf's stdlib logger is discarded
  (`pdf.quiet_engine_logs`) and its `warnings` are suppressed for the parse: both interpolate
  values parsed out of the upload.
"""

from __future__ import annotations

import io
import warnings
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..errors import CitationResolutionError, ExportBudgetError, RendererUnavailableError
from ..model import ExportCitation, ExportDocument, ExportFormat, ExportLimits, ExportTheme
from .common import RenderedArtifact, assert_document_cited, assert_within_bytes
from .pdf import PDF_MEDIA_TYPE, quiet_engine_logs, render_pdf
from .pdf_html import ExportProof
from .pdf_sanitize import strip_active_catalog, strip_active_pages

PDF_MAGIC = b"%PDF-"
_ALTERNATIVE = ExportTheme.CLASSIQUE.value
# The note sits in the top margin, right-aligned, in PDF user space (points from bottom-left).
_NOTE_WIDTH = 230.0
_NOTE_HEIGHT = 34.0
_NOTE_INSET = 12.0
# Per-stream decompression ceiling while the upload is parsed and rewritten. The source itself is
# capped at 6 MiB by the API; 16 MB of inflated output per stream is ample for a real page and
# stops a zip bomb long before the 320m container limit.
DECOMPRESSION_LIMIT_BYTES = 16 * 1024 * 1024
_PYPDF_LIMITS = {
    "maximum_declared_stream_length": DECOMPRESSION_LIMIT_BYTES,
    "array_based_stream_maximum_output_length": DECOMPRESSION_LIMIT_BYTES,
    "zlib_maximum_output_length": DECOMPRESSION_LIMIT_BYTES,
    "lzw_maximum_output_length": DECOMPRESSION_LIMIT_BYTES,
    "run_length_maximum_output_length": DECOMPRESSION_LIMIT_BYTES,
    "brotli_maximum_output_length": DECOMPRESSION_LIMIT_BYTES,
    "jbig2_maximum_output_length": DECOMPRESSION_LIMIT_BYTES,
    "image_maximum_buffer_size": DECOMPRESSION_LIMIT_BYTES,
}


class SourceDocument(BaseModel):
    """The run's original upload, as the API served it. Bytes are document content: no repr."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str
    version_id: str
    content: bytes = Field(repr=False)

    def __repr__(self) -> str:
        return (
            f"SourceDocument(document_id={self.document_id!r}, version_id={self.version_id!r}, "
            f"byte_size={len(self.content)})"
        )

    def __str__(self) -> str:
        return self.__repr__()


def _load_pypdf() -> Any:
    try:
        import pypdf
        import pypdf.annotations  # a submodule: not bound by `import pypdf` alone
        import pypdf.errors
    except ImportError:
        raise RendererUnavailableError(
            "the PDF toolkit is not installed in this deployment",
            engine="pypdf",
            reason="engine_unavailable",
            required_capability="pypdf",
            available_alternative=_ALTERNATIVE,
        ) from None
    # Before the first parse, not after WeasyPrint loads: the source is read first.
    quiet_engine_logs()
    return pypdf


def _refuse_source(reason: str) -> RendererUnavailableError:
    return RendererUnavailableError(
        "the source document cannot carry the original theme",
        theme=ExportTheme.ORIGINAL.value,
        reason=reason,
        available_alternative=_ALTERNATIVE,
    )


def _hit_limit(pypdf: Any, exc: BaseException) -> bool:
    """pypdf wraps `LimitReachedError` (e.g. in `PdfReadError`); walk the chain to find it."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, pypdf.errors.LimitReachedError):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _parse_failure(pypdf: Any, exc: BaseException) -> RendererUnavailableError:
    if _hit_limit(pypdf, exc):
        return _refuse_source("source_decompression_limit")
    return _refuse_source("source_unreadable")


def _open_source(pypdf: Any, content: bytes, limits: ExportLimits) -> Any:
    if not content.startswith(PDF_MAGIC):
        raise _refuse_source("source_not_pdf")
    try:
        reader = pypdf.PdfReader(io.BytesIO(content))
        encrypted = bool(reader.is_encrypted)
        # Not counted when encrypted: pypdf would need the password (and a crypto backend).
        page_count = 0 if encrypted else len(reader.pages)
    except Exception as exc:  # noqa: BLE001 - a parser message can quote document bytes; the
        # class of failure is all that leaves, and it is a refusal (closed), not a retry.
        raise _parse_failure(pypdf, exc) from None
    if encrypted:
        raise _refuse_source("source_encrypted")
    if page_count < 1:
        raise _refuse_source("source_has_no_pages")
    if page_count > limits.max_pages - 1:
        # Refused before any page is copied: appending first and counting after let a huge page
        # tree be materialised in memory only to be refused. One page is kept for the appendix.
        raise RendererUnavailableError(
            "the source document has more pages than an export may carry",
            theme=ExportTheme.ORIGINAL.value,
            reason="source_too_many_pages",
            page_count=page_count,
            max_pages=limits.max_pages,
            available_alternative=_ALTERNATIVE,
        )
    return reader


def citations_by_page(
    document: ExportDocument, source: SourceDocument
) -> Mapping[int, tuple[ExportCitation, ...]]:
    """The document's citations that point into THIS source version, grouped by page."""
    grouped: dict[int, list[ExportCitation]] = defaultdict(list)
    for citation in document.citations:
        if str(citation.document_id) == source.document_id and str(citation.version_id) == (
            source.version_id
        ):
            grouped[citation.page].append(citation)
    return {page: tuple(items) for page, items in sorted(grouped.items())}


def note_text(citations: Sequence[ExportCitation]) -> str:
    """Identifiers only, ASCII-safe: the note is drawn with a base-14 font by the viewer."""
    return "DocAgent: " + " ".join(f"{c.label} #{c.block_id}" for c in citations)


def _annotate(pypdf: Any, writer: Any, index: int, citations: Sequence[ExportCitation]) -> None:
    box = writer.pages[index].mediabox
    right = float(box.right) - _NOTE_INSET
    top = float(box.top) - _NOTE_INSET
    left = max(float(box.left) + _NOTE_INSET, right - _NOTE_WIDTH)
    note = pypdf.annotations.FreeText(
        text=note_text(citations),
        rect=(left, top - _NOTE_HEIGHT, right, top),
        font="Helvetica",
        font_size="8pt",
        font_color="1a1a1a",
        border_color="b45309",
        background_color="fef3c7",
    )
    writer.add_annotation(page_number=index, annotation=note)


def _stamp(pypdf: Any, reader: Any, document: ExportDocument, source: SourceDocument) -> Any:
    writer = pypdf.PdfWriter()
    writer.append(reader, import_outline=False)
    strip_active_pages(writer)  # before the notes are added, so they are never stripped
    page_total = len(writer.pages)
    for page, citations in citations_by_page(document, source).items():
        if page > page_total:
            # The citation names a page this version does not have: it does not describe this
            # file, so stamping anything would be a guess.
            raise CitationResolutionError(
                "citation page is outside the source document",
                marker=citations[0].marker,
                page=page,
                page_count=page_total,
            )
        _annotate(pypdf, writer, page - 1, citations)
    return writer


def render_original_pdf(
    document: ExportDocument,
    source: SourceDocument,
    *,
    proof: ExportProof | None = None,
    limits: ExportLimits | None = None,
) -> RenderedArtifact:
    """Source pages + per-page citation notes + the report appended in the classique theme."""
    bounds = limits or ExportLimits()
    assert_document_cited(document)
    pypdf = _load_pypdf()
    # Rendered first, outside the source's parse: it is our own HTML, not the upload.
    appendix = render_pdf(document, theme=ExportTheme.CLASSIQUE, proof=proof, limits=bounds)
    with warnings.catch_warnings(), pypdf.apply_configuration(**_PYPDF_LIMITS):
        # pypdf's warnings can interpolate parsed values; none may reach stderr.
        warnings.simplefilter("ignore")
        reader = _open_source(pypdf, source.content, bounds)
        try:
            payload, page_count = _assemble(pypdf, reader, document, source, appendix.content)
        except (CitationResolutionError, ExportBudgetError):
            raise
        except Exception as exc:  # noqa: BLE001 - see `_open_source`: class only, refused.
            raise _parse_failure(pypdf, exc) from None
    if page_count > bounds.max_pages:
        # Source pages were bounded before the copy; this catches source + appendix together.
        raise ExportBudgetError(
            "page count exceeds the export bound",
            format=ExportFormat.PDF.value,
            page_count=page_count,
            max_pages=bounds.max_pages,
        )
    payload = assert_within_bytes(payload, limits=bounds, fmt=ExportFormat.PDF)
    return RenderedArtifact(
        format=ExportFormat.PDF, media_type=PDF_MEDIA_TYPE, content=payload, page_count=page_count
    )


def _assemble(
    pypdf: Any, reader: Any, document: ExportDocument, source: SourceDocument, appendix: bytes
) -> tuple[bytes, int]:
    """Copy, strip, stamp, append the appendix, strip the catalog, serialise."""
    writer = _stamp(pypdf, reader, document, source)
    writer.append(pypdf.PdfReader(io.BytesIO(appendix)), import_outline=False)
    strip_active_catalog(writer)
    # Objects the strip detached (an embedded file's bytes, a script, a URI action) would still be
    # serialised as unreferenced objects; drop them so the export does not carry them at all.
    writer.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
    page_count = len(writer.pages)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue(), page_count


__all__ = ["PDF_MAGIC", "SourceDocument", "citations_by_page", "note_text", "render_original_pdf"]

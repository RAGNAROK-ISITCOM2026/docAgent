"""CSV export: one row per (section, citation), with spreadsheet formula injection neutralised.

A CSV cell is executable in every major spreadsheet, so a passage beginning `=`, `+`, `-` or `@`
is a code-execution vector that arrives inside a document the tenant uploaded. Every cell is
therefore prefixed before it is quoted. An UNSUPPORTED section still gets its row: a gap is a
finding, and dropping the row would make an incomplete export look complete.
"""

from __future__ import annotations

import csv
import io

from docagent_shared.report import SectionStatus

from ..model import ExportDocument, ExportFormat, ExportLimits
from .common import RenderedArtifact, assert_document_cited, assert_within_bytes

CSV_MEDIA_TYPE = "text/csv; charset=utf-8"
CSV_DELIMITER = ","
CSV_LINE_TERMINATOR = "\r\n"  # RFC 4180, so the bytes do not depend on the host newline

# Leading characters a spreadsheet treats as the start of a formula. Tab and CR are included
# because Excel strips them and then re-reads the following character as the first one.
FORMULA_LEADERS: frozenset[str] = frozenset(("=", "+", "-", "@", "\t", "\r"))
FORMULA_GUARD = "'"

CSV_COLUMNS = (
    "section_id",
    "kind",
    "status",
    "title_key",
    "required",
    "marker",
    "document_id",
    "version_id",
    "page_number",
    "block_id",
    "source_hash",
    "body",
)


def neutralise_cell(value: object) -> str:
    """Make one cell inert. The guard is visible on purpose: a silent change hides the payload."""
    text = "" if value is None else str(value)
    if text and text[0] in FORMULA_LEADERS:
        return FORMULA_GUARD + text
    return text


def render_csv(document: ExportDocument, *, limits: ExportLimits | None = None) -> RenderedArtifact:
    """Flattened, deterministic CSV bytes: declared delimiter, declared terminator, UTF-8."""
    bounds = limits or ExportLimits()
    assert_document_cited(document)

    buffer = io.StringIO(newline="")
    # QUOTE_ALL: no cell's meaning depends on whether it happened to contain the delimiter.
    writer = csv.writer(
        buffer,
        delimiter=CSV_DELIMITER,
        quotechar='"',
        quoting=csv.QUOTE_ALL,
        lineterminator=CSV_LINE_TERMINATOR,
    )
    writer.writerow(CSV_COLUMNS)
    for section in document.sections:
        body = " ".join(section.body_lines)
        if section.status is SectionStatus.UNSUPPORTED:
            writer.writerow(
                [
                    neutralise_cell(cell)
                    for cell in (
                        section.section_id,
                        section.kind.value,
                        section.status.value,
                        section.title_key,
                        section.required,
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        body,
                    )
                ]
            )
            continue
        for citation in section.citations:
            writer.writerow(
                [
                    neutralise_cell(cell)
                    for cell in (
                        section.section_id,
                        section.kind.value,
                        section.status.value,
                        section.title_key,
                        section.required,
                        citation.marker,
                        citation.document_id,
                        citation.version_id,
                        citation.page,
                        citation.block_id,
                        citation.content_hash,
                        body,
                    )
                ]
            )

    payload = assert_within_bytes(
        buffer.getvalue().encode("utf-8"), limits=bounds, fmt=ExportFormat.CSV
    )
    return RenderedArtifact(
        format=ExportFormat.CSV, media_type=CSV_MEDIA_TYPE, content=payload, page_count=0
    )


__all__ = [
    "CSV_COLUMNS",
    "CSV_DELIMITER",
    "CSV_LINE_TERMINATOR",
    "CSV_MEDIA_TYPE",
    "FORMULA_GUARD",
    "FORMULA_LEADERS",
    "neutralise_cell",
    "render_csv",
]

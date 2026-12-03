"""DOCX export, written with the standard library only.

A .docx is a ZIP of XML parts, so no third-party package is required and none is declared in
`pyproject.toml`. Determinism needs care in two places: every ZIP entry gets a fixed timestamp
(a real one would make the bytes differ run to run and break the manifest hash), and no
`docProps` part is emitted, because its `dcterms:created` is exactly such a timestamp.

Text is XML-escaped here even though passages were already escaped upstream: a format must
neutralise its own markup, not assume someone else did it.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterable, Sequence

from docagent_shared.report import SectionStatus

from ..model import ExportDocument, ExportFormat, ExportLimits
from .common import RenderedArtifact, assert_document_cited, assert_within_bytes

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# Fixed ZIP timestamp: the minimum the ZIP format can represent. Nothing about the export date
# belongs in the artifact; the manifest records `exported_at`.
_FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.'
    'openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)

_ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="word/document.xml"/>'
    "</Relationships>"
)


def xml_text(value: str) -> str:
    """Escape for an XML text node and drop every character XML 1.0 cannot carry."""
    kept = [
        char
        for char in value
        if char in ("\t", "\n", "\r")
        or 0x20 <= ord(char) <= 0xD7FF
        or 0xE000 <= ord(char) <= 0xFFFD
    ]
    return (
        "".join(kept)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _paragraph(text: str, *, rtl: bool, style: str | None = None) -> str:
    properties: list[str] = []
    if style is not None:
        properties.append(f'<w:pStyle w:val="{xml_text(style)}"/>')
    if rtl:
        properties.append("<w:bidi/>")
    prefix = f"<w:pPr>{''.join(properties)}</w:pPr>" if properties else ""
    run_properties = "<w:rPr><w:rtl/></w:rPr>" if rtl else ""
    body = f'<w:t xml:space="preserve">{xml_text(text)}</w:t>'
    return f"<w:p>{prefix}<w:r>{run_properties}{body}</w:r></w:p>"


def _document_paragraphs(document: ExportDocument) -> Iterable[str]:
    rtl = document.rtl
    yield _paragraph(document.template_id, rtl=rtl, style="Title")
    yield _paragraph(f"structure_id: {document.structure_id}", rtl=False)
    yield _paragraph(f"run_id: {document.run_id}", rtl=False)
    for section in document.sections:
        # The i18n key, not prose: FR/AR wording is the UI's job, so the artifact stays neutral.
        yield _paragraph(section.title_key, rtl=rtl, style="Heading1")
        yield _paragraph(f"status: {section.status.value}", rtl=False)
        for line in section.body_lines:
            yield _paragraph(line, rtl=rtl)
        if section.status is SectionStatus.UNSUPPORTED:
            continue
        for citation in section.citations:
            # Reference lines are ids and numbers: left to right even in an RTL document.
            yield _paragraph(citation.reference(), rtl=False)


def _document_xml(document: ExportDocument) -> str:
    paragraphs = "".join(_document_paragraphs(document))
    section_properties = "<w:sectPr>" + ("<w:bidi/>" if document.rtl else "") + "</w:sectPr>"
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}"><w:body>{paragraphs}{section_properties}</w:body>'
        "</w:document>"
    )


def _write_part(archive: zipfile.ZipFile, name: str, text: str) -> None:
    info = zipfile.ZipInfo(name, date_time=_FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 0  # fixed, so the bytes do not depend on the build host
    info.external_attr = 0o600 << 16
    archive.writestr(info, text.encode("utf-8"))


def render_docx(
    document: ExportDocument, *, limits: ExportLimits | None = None
) -> RenderedArtifact:
    """Deterministic DOCX bytes; RTL paragraphs are marked so Word lays them out itself."""
    bounds = limits or ExportLimits()
    assert_document_cited(document)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        _write_part(archive, "[Content_Types].xml", _CONTENT_TYPES)
        _write_part(archive, "_rels/.rels", _ROOT_RELS)
        _write_part(archive, "word/document.xml", _document_xml(document))
    payload = assert_within_bytes(buffer.getvalue(), limits=bounds, fmt=ExportFormat.DOCX)
    return RenderedArtifact(
        format=ExportFormat.DOCX, media_type=DOCX_MEDIA_TYPE, content=payload, page_count=0
    )


def docx_parts(payload: bytes) -> Sequence[str]:
    """Part names inside a produced archive. Used by tests and by operators checking an artifact."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return tuple(archive.namelist())


__all__ = ["DOCX_MEDIA_TYPE", "docx_parts", "render_docx", "xml_text"]

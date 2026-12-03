"""JSON export: the structural baseline the other three formats flatten or lay out.

Deterministic by construction — sorted keys, fixed separators, no timestamp, no locale-dependent
formatting — so two runs over the same document produce byte-identical files and a manifest hash
means something. Passage text arrives already escaped; JSON's own string escaping keeps it inert.
"""

from __future__ import annotations

import json

from ..model import ExportDocument, ExportFormat, ExportLimits
from .common import RenderedArtifact, assert_document_cited, assert_within_bytes

JSON_MEDIA_TYPE = "application/json"
JSON_SCHEMA_ID = "https://docagent.local/schemas/export-document.json"
EXPORT_DOCUMENT_VERSION = "1.0.0"


def export_payload(document: ExportDocument) -> dict[str, object]:
    """The canonical dictionary. CSV flattens it; PDF and DOCX lay it out."""
    assert_document_cited(document)
    return {
        "schema_id": JSON_SCHEMA_ID,
        "export_document_version": EXPORT_DOCUMENT_VERSION,
        "tenant_id": str(document.tenant_id),
        "run_id": document.run_id,
        "structure_id": document.structure_id,
        "template_id": document.template_id,
        "locale": document.locale,
        "direction": "rtl" if document.rtl else "ltr",
        "include_citations": document.include_citations,
        "section_count": len(document.sections),
        "citation_count": len(document.citations),
        "unsupported_section_ids": list(document.unsupported_section_ids),
        "sections": [
            {
                "section_id": section.section_id,
                "kind": section.kind.value,
                "title_key": section.title_key,
                "status": section.status.value,
                "required": section.required,
                "body_lines": list(section.body_lines),
                "citations": [
                    {"marker": citation.marker, **citation.as_source()}
                    for citation in section.citations
                ],
            }
            for section in document.sections
        ],
        "citations": [
            {"marker": citation.marker, **citation.as_source()}
            for citation in document.citations
        ],
    }


def render_json(
    document: ExportDocument, *, limits: ExportLimits | None = None
) -> RenderedArtifact:
    """Schema-conformant, deterministic JSON bytes."""
    bounds = limits or ExportLimits()
    # allow_nan=False: a non-finite number would emit `NaN`, which is not JSON and would make a
    # downstream parser's behaviour the thing that decides what the export says.
    text = json.dumps(
        export_payload(document),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    payload = assert_within_bytes(
        (text + "\n").encode("utf-8"), limits=bounds, fmt=ExportFormat.JSON
    )
    return RenderedArtifact(
        format=ExportFormat.JSON, media_type=JSON_MEDIA_TYPE, content=payload, page_count=0
    )


__all__ = [
    "EXPORT_DOCUMENT_VERSION",
    "JSON_MEDIA_TYPE",
    "JSON_SCHEMA_ID",
    "export_payload",
    "render_json",
]

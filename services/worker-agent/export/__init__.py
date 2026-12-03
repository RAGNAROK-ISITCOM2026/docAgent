"""export: deterministic, fully cited report rendering and the four artifact renderers.

Library mode: no process, no network, no storage client. `render_report` builds the cited report,
`build_export_document` proves ACL and citation resolvability, the four renderers turn that into
bytes, and `build_manifest` records what was exported.
"""

from __future__ import annotations

from .citations import (
    assert_citation_invariant,
    assert_section_invariant,
    citation_key,
    collect_citations,
    escape_passage,
    format_marker,
    marker_for,
    quote_excerpt,
)
from .errors import (
    CitationResolutionError,
    ExportBudgetError,
    ExportError,
    ExportForbiddenError,
    RendererUnavailableError,
)
from .manifest import (
    ArtifactRecord,
    ExportManifest,
    ReviewRecord,
    ValidationRecord,
    artifact_key,
    build_manifest,
    manifest_bytes,
)
from .model import (
    ExportAclPort,
    ExportCitation,
    ExportDocument,
    ExportFormat,
    ExportLimits,
    ExportPermission,
    ExportSection,
    assert_export_allowed,
    build_export_document,
    is_rtl,
)
from .renderers import (
    EmbeddedFontPdfEngine,
    LatinPdfEngine,
    PdfEnginePort,
    RenderedArtifact,
    render_csv,
    render_docx,
    render_json,
    render_pdf,
)
from .report import (
    BUDGET_TRUNCATED_BODY_KEY,
    NO_EVIDENCE_BODY_KEY,
    PARTIAL_EVIDENCE_BODY_KEY,
    SectionGeneratorPort,
    render_report,
)

__all__ = [
    "BUDGET_TRUNCATED_BODY_KEY",
    "NO_EVIDENCE_BODY_KEY",
    "PARTIAL_EVIDENCE_BODY_KEY",
    "ArtifactRecord",
    "CitationResolutionError",
    "EmbeddedFontPdfEngine",
    "ExportAclPort",
    "ExportBudgetError",
    "ExportCitation",
    "ExportDocument",
    "ExportError",
    "ExportForbiddenError",
    "ExportFormat",
    "ExportLimits",
    "ExportManifest",
    "ExportPermission",
    "ExportSection",
    "LatinPdfEngine",
    "PdfEnginePort",
    "RenderedArtifact",
    "RendererUnavailableError",
    "ReviewRecord",
    "SectionGeneratorPort",
    "ValidationRecord",
    "artifact_key",
    "assert_citation_invariant",
    "assert_export_allowed",
    "assert_section_invariant",
    "build_export_document",
    "build_manifest",
    "citation_key",
    "collect_citations",
    "escape_passage",
    "format_marker",
    "is_rtl",
    "manifest_bytes",
    "marker_for",
    "quote_excerpt",
    "render_csv",
    "render_docx",
    "render_json",
    "render_pdf",
    "render_report",
]

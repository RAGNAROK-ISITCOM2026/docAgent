"""export: deterministic, fully cited report rendering (P2 library mode, no process, no network)."""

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
    "SectionGeneratorPort",
    "assert_citation_invariant",
    "assert_section_invariant",
    "citation_key",
    "collect_citations",
    "escape_passage",
    "format_marker",
    "marker_for",
    "quote_excerpt",
    "render_report",
]

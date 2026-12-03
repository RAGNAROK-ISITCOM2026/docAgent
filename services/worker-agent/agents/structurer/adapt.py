"""Bend a template outline to the evidence statistics that actually exist."""

from __future__ import annotations

from collections.abc import Sequence

from docagent_shared.evidence import EvidenceProfile
from docagent_shared.report import SectionKind, SectionSpec

# Security property of this module: the outline is a function of the subject and of evidence
# STATISTICS only. No code path here accepts or inspects chunk text, so a retrieved document
# can never choose the report's shape.

MIN_DOCUMENTS_FOR_COMPARISON = 2
MIN_DATED_CHUNKS_FOR_TIMELINE = 3
MIN_NUMERIC_CHUNKS_FOR_FIGURES = 1

SOURCES_SECTION_ID = "sources"
SOURCES_MAX_TOKENS = 800
TITLE_KEY_PREFIX = "report.section."

# A kind that cannot be supported becomes a weaker kind rather than disappearing.
_DEGRADATIONS: dict[SectionKind, SectionKind] = {
    SectionKind.COMPARISON: SectionKind.FINDINGS,
    SectionKind.TIMELINE: SectionKind.CONTEXT,
}


def adapt_to_evidence(
    sections: Sequence[SectionSpec],
    profile: EvidenceProfile,
) -> tuple[tuple[SectionSpec, ...], tuple[str, ...]]:
    """Drop, degrade or keep each section against the evidence profile; return it with the audit ids."""
    kept: list[SectionSpec] = []
    adapted: list[str] = []
    template_sources: SectionSpec | None = None
    sources_index: int | None = None

    for index, spec in enumerate(sections):
        if spec.kind is SectionKind.SOURCES:
            if template_sources is None:
                template_sources, sources_index = spec, index
            else:
                adapted.append(f"sources_duplicate_dropped:{spec.section_id}")
            continue  # re-attached last, below

        current = spec
        target = _DEGRADATIONS.get(current.kind)
        if target is not None and not _has_support(current.kind, profile):
            adapted.append(f"{current.kind.value}_to_{target.value}:{current.section_id}")
            current = current.model_copy(update={"kind": target, "title_key": _title_key(target)})
        elif current.kind is SectionKind.FIGURES and not _has_support(SectionKind.FIGURES, profile):
            if not current.required:
                adapted.append(f"figures_dropped:{current.section_id}")
                continue
            adapted.append(f"figures_unsupported:{current.section_id}")

        if profile.chunk_count < current.min_evidence:
            if not current.required:
                adapted.append(f"dropped_insufficient_evidence:{current.section_id}")
                continue
            # A required section is kept even when unmet: it renders as UNSUPPORTED, and that
            # gap is itself a finding — dropping it would hide the gap from the reviewer.
            adapted.append(f"unsupported_insufficient_evidence:{current.section_id}")

        kept.append(current)

    kept.append(_resolve_sources(template_sources, sources_index, len(sections), adapted))
    return tuple(kept), tuple(adapted)


def _has_support(kind: SectionKind, profile: EvidenceProfile) -> bool:
    if kind is SectionKind.COMPARISON:
        return profile.distinct_documents >= MIN_DOCUMENTS_FOR_COMPARISON
    if kind is SectionKind.TIMELINE:
        return profile.chunks_with_dates >= MIN_DATED_CHUNKS_FOR_TIMELINE
    if kind is SectionKind.FIGURES:
        return profile.numeric_dense_chunks >= MIN_NUMERIC_CHUNKS_FOR_FIGURES
    return True


def _resolve_sources(
    template_sources: SectionSpec | None,
    sources_index: int | None,
    section_total: int,
    adapted: list[str],
) -> SectionSpec:
    """SOURCES is always last and always required: provenance is never optional."""
    if template_sources is None:
        adapted.append("sources_appended")
        return SectionSpec(
            section_id=SOURCES_SECTION_ID,
            kind=SectionKind.SOURCES,
            title_key=_title_key(SectionKind.SOURCES),
            required=True,
            min_evidence=0,
            max_tokens=SOURCES_MAX_TOKENS,
        )
    if sources_index != section_total - 1:
        adapted.append(f"sources_moved_last:{template_sources.section_id}")
    if not template_sources.required:
        adapted.append(f"sources_required:{template_sources.section_id}")
        return template_sources.model_copy(update={"required": True})
    return template_sources


def _title_key(kind: SectionKind) -> str:
    return f"{TITLE_KEY_PREFIX}{kind.value}"

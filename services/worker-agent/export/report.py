"""Render a selected report structure against an Evidence Pack: every claim cited, gaps shown."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from docagent_shared.context import RequestContext
from docagent_shared.errors import RenderError, TenantIsolationError
from docagent_shared.evidence import EvidencePack, Provenance, ScoredChunk
from docagent_shared.ports import ClockPort, LoggerPort
from docagent_shared.report import (
    RenderedSection,
    Report,
    ReportStructure,
    SectionSpec,
    SectionStatus,
)

from .citations import (
    assert_citation_invariant,
    citation_key,
    collect_citations,
    has_provenance,
    marker_for,
    quote_excerpt,
)

# Fixed strings are i18n keys, never literals: FR/AR/RTL wording stays the UI's job.
NO_EVIDENCE_BODY_KEY = "report.section.no_evidence"
PARTIAL_EVIDENCE_BODY_KEY = "report.section.partial_evidence"
BUDGET_TRUNCATED_BODY_KEY = "report.section.evidence_truncated"

_CHARS_PER_TOKEN = 4  # coarse budget conversion; a renderer must never need a tokenizer


@runtime_checkable
class SectionGeneratorPort(Protocol):
    """Optional prose generation. None in P0/P2 library mode; the body is then deterministic."""

    def generate(
        self,
        *,
        spec: SectionSpec,
        excerpts: Sequence[str],
        markers: Sequence[str],
        ctx: RequestContext,
    ) -> str: ...


def render_report(
    structure: ReportStructure,
    pack: EvidencePack,
    *,
    ctx: RequestContext,
    clock: ClockPort,
    logger: LoggerPort,
    generator: SectionGeneratorPort | None = None,
) -> Report:
    """Walk the structure in order and render one section per spec, status driven by evidence."""
    ctx.requires_content_access()  # ACL before the work; results are re-checked per section
    started = clock.now()
    logger.info(
        "report.render.start",
        **_fields(
            ctx.log_fields(),
            structure.log_fields(),
            evidence_chunk_count=len(pack.chunks),
            evidence_truncated=pack.truncated,
            generator="injected" if generator is not None else "deterministic",
        ),
    )

    sections: list[RenderedSection] = []
    for spec in structure.sections:
        # Structure order is authoritative; evidence never reorders or removes a section.
        sections.append(
            _render_section(spec, pack, ctx=ctx, clock=clock, logger=logger, generator=generator)
        )

    report = Report(
        structure=structure,
        sections=tuple(sections),
        generated_at=clock.now(),
        run_id=ctx.run_id,
    )
    logger.info(
        "report.render.done",
        **_fields(
            ctx.log_fields(),
            report.log_fields(),
            supported_count=_count(sections, SectionStatus.SUPPORTED),
            partial_count=_count(sections, SectionStatus.PARTIAL),
            duration_ms=_elapsed_ms(started, report.generated_at),
        ),
    )
    return report


def _render_section(
    spec: SectionSpec,
    pack: EvidencePack,
    *,
    ctx: RequestContext,
    clock: ClockPort,
    logger: LoggerPort,
    generator: SectionGeneratorPort | None,
) -> RenderedSection:
    begun = clock.now()
    available = tuple(pack.for_section(spec.section_id))
    _assert_tenant_scope(available, spec=spec, ctx=ctx)
    citable = tuple(scored for scored in available if has_provenance(scored.chunk.provenance))

    status = _status_for(spec, citable)
    selected, budget_cut = _select_within_budget(citable, spec.max_tokens)
    citations = collect_citations(selected)

    if status is SectionStatus.UNSUPPORTED:
        # A gap is a finding the reviewer must see: emitted, never invented, never omitted.
        body = NO_EVIDENCE_BODY_KEY
        citations = ()
    else:
        body = _build_body(
            spec,
            selected,
            citations,
            status=status,
            budget_cut=budget_cut,
            ctx=ctx,
            generator=generator,
        )

    assert_citation_invariant(
        section_id=spec.section_id, status=status, body=body, citations=citations
    )
    section = RenderedSection(spec=spec, body=body, citations=citations, status=status)
    logger.info(
        "report.section.rendered",
        **_fields(
            ctx.log_fields(),
            section.log_fields(),
            required=spec.required,
            min_evidence=spec.min_evidence,
            max_tokens=spec.max_tokens,
            available_count=len(available),
            citable_count=len(citable),
            selected_count=len(selected),
            uncitable_count=len(available) - len(citable),
            evidence_tokens=sum(scored.chunk.token_count for scored in selected),
            budget_cut=budget_cut,
            duration_ms=_elapsed_ms(begun, clock.now()),
        ),
    )
    return section


def _status_for(spec: SectionSpec, citable: Sequence[ScoredChunk]) -> SectionStatus:
    """No citable evidence -> UNSUPPORTED; below min_evidence -> PARTIAL; otherwise SUPPORTED."""
    if not citable:
        return SectionStatus.UNSUPPORTED
    if len(citable) >= max(1, spec.min_evidence):
        return SectionStatus.SUPPORTED
    return SectionStatus.PARTIAL


def _select_within_budget(
    citable: Sequence[ScoredChunk], max_tokens: int
) -> tuple[tuple[ScoredChunk, ...], bool]:
    """Citation order drives selection, so a budget cut is deterministic and ascending."""
    ordered = tuple(
        sorted(
            citable,
            key=lambda scored: (citation_key(scored.chunk.provenance), str(scored.chunk.chunk_id)),
        )
    )
    if max_tokens <= 0:
        return ordered, False
    kept: list[ScoredChunk] = []
    spent = 0
    for scored in ordered:
        cost = max(1, scored.chunk.token_count)
        if kept and spent + cost > max_tokens:
            break
        kept.append(scored)
        spent += cost
    return tuple(kept), len(kept) < len(ordered)


def _build_body(
    spec: SectionSpec,
    selected: Sequence[ScoredChunk],
    citations: Sequence[Provenance],
    *,
    status: SectionStatus,
    budget_cut: bool,
    ctx: RequestContext,
    generator: SectionGeneratorPort | None,
) -> str:
    lines: list[str] = []
    if status is SectionStatus.PARTIAL:
        lines.append(PARTIAL_EVIDENCE_BODY_KEY)
    if budget_cut:
        lines.append(BUDGET_TRUNCATED_BODY_KEY)

    markers: list[str] = []
    excerpts: list[str] = []
    remaining = spec.max_tokens * _CHARS_PER_TOKEN if spec.max_tokens > 0 else None
    for scored in selected:
        excerpt = quote_excerpt(scored.chunk.text, max_chars=remaining)
        if remaining is not None:
            remaining = max(1, remaining - len(excerpt))
        markers.append(marker_for(citations, scored.chunk.provenance))
        excerpts.append(excerpt)

    if generator is None:
        # Deterministic default: quoted evidence cannot hallucinate and needs no model
        # on a 0-GPU VPS.
        lines.extend(f"{marker} {excerpt}" for marker, excerpt in zip(markers, excerpts))
        return "\n".join(lines)

    prose = generator.generate(spec=spec, excerpts=tuple(excerpts), markers=tuple(markers), ctx=ctx)
    if not isinstance(prose, str) or not prose.strip():
        raise RenderError("section generator returned no usable body", section_id=spec.section_id)
    lines.append(prose.strip())
    return "\n".join(lines)


def _assert_tenant_scope(
    chunks: Sequence[ScoredChunk], *, spec: SectionSpec, ctx: RequestContext
) -> None:
    """Post-retrieval re-check: a foreign chunk raises, it is never logged and skipped."""
    foreign = sum(1 for scored in chunks if scored.chunk.tenant_id != ctx.tenant_id)
    if foreign:
        raise TenantIsolationError(
            "section evidence escapes the request tenant",
            section_id=spec.section_id,
            foreign_chunk_count=foreign,
            chunk_count=len(chunks),
            tenant_id=ctx.tenant_id,
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
        )


def _fields(*groups: Mapping[str, object], **extra: object) -> dict[str, object]:
    """Merge log field groups; overlapping identifier keys must not crash a log call."""
    merged: dict[str, object] = {}
    for group in groups:
        merged.update(group)
    merged.update(extra)
    return merged


def _count(sections: Sequence[RenderedSection], status: SectionStatus) -> int:
    return sum(1 for section in sections if section.status is status)


def _elapsed_ms(start: datetime, end: datetime) -> int:
    return max(0, int((end - start).total_seconds() * 1000))


__all__ = [
    "BUDGET_TRUNCATED_BODY_KEY",
    "NO_EVIDENCE_BODY_KEY",
    "PARTIAL_EVIDENCE_BODY_KEY",
    "SectionGeneratorPort",
    "render_report",
]

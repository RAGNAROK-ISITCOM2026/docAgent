"""adapt_to_evidence: drop, degrade or keep each section against evidence statistics only."""

from __future__ import annotations

from docagent_shared.evidence import EvidenceProfile
from docagent_shared.report import SectionKind, SectionSpec

from agents.structurer.adapt import (
    MIN_DATED_CHUNKS_FOR_TIMELINE,
    MIN_DOCUMENTS_FOR_COMPARISON,
    MIN_NUMERIC_CHUNKS_FOR_FIGURES,
    adapt_to_evidence,
)


def _spec(
    section_id: str,
    kind: SectionKind,
    *,
    required: bool = True,
    min_evidence: int = 1,
) -> SectionSpec:
    return SectionSpec(
        section_id=section_id,
        kind=kind,
        title_key=f"report.section.{kind.value}",
        required=required,
        min_evidence=min_evidence,
        max_tokens=600,
    )


def test_degradation_preserves_the_evidence_query_key() -> None:
    spec = SectionSpec(
        section_id="cmp",
        kind=SectionKind.COMPARISON,
        title_key="report.section.comparison",
        required=True,
        min_evidence=0,
        max_tokens=600,
        evidence_query="structurer.query.comparison_criteria",
    )
    kept, _ = adapt_to_evidence((spec,), _profile(distinct_documents=1))

    # A query key is static i18n, resolved later: adaptation never rewrites it.
    assert kept[0].kind is SectionKind.FINDINGS
    assert kept[0].evidence_query == "structurer.query.comparison_criteria"


def _profile(
    *,
    chunk_count: int = 10,
    distinct_documents: int | None = None,
    chunks_with_dates: int | None = None,
    numeric_dense_chunks: int | None = None,
    max_score: float = 0.81,
    languages: frozenset[str] = frozenset({"fr"}),
) -> EvidenceProfile:
    # Sub-counts default to a clamp on chunk_count: the profile refuses an incoherent one.
    return EvidenceProfile(
        chunk_count=chunk_count,
        distinct_documents=(
            min(3, chunk_count) if distinct_documents is None else distinct_documents
        ),
        chunks_with_dates=(min(5, chunk_count) if chunks_with_dates is None else chunks_with_dates),
        numeric_dense_chunks=(
            min(2, chunk_count) if numeric_dense_chunks is None else numeric_dense_chunks
        ),
        max_score=max_score,
        languages=languages,
    )


def _ids(sections: tuple[SectionSpec, ...]) -> list[str]:
    return [section.section_id for section in sections]


def _kinds(sections: tuple[SectionSpec, ...]) -> list[SectionKind]:
    return [section.kind for section in sections]


# --- optional vs required when min_evidence cannot be met ---------------------------------


def test_optional_section_with_unmet_min_evidence_is_dropped() -> None:
    sections = (
        _spec("overview", SectionKind.EXECUTIVE_SUMMARY, min_evidence=1),
        _spec("extra", SectionKind.APPENDIX, required=False, min_evidence=9),
    )
    kept, adapted = adapt_to_evidence(sections, _profile(chunk_count=3))

    assert _ids(kept) == ["overview", "sources"]
    assert "dropped_insufficient_evidence:extra" in adapted


def test_required_section_with_unmet_min_evidence_is_kept_for_unsupported_rendering() -> None:
    sections = (_spec("risks", SectionKind.RISKS, required=True, min_evidence=9),)
    kept, adapted = adapt_to_evidence(sections, _profile(chunk_count=1))

    # Its absence is itself a finding: the section stays and renders as UNSUPPORTED.
    assert _ids(kept) == ["risks", "sources"]
    assert "unsupported_insufficient_evidence:risks" in adapted


def test_zero_evidence_keeps_required_sections_and_drops_optional_ones() -> None:
    sections = (
        _spec("req", SectionKind.FINDINGS, required=True, min_evidence=1),
        _spec("opt", SectionKind.RECOMMENDATIONS, required=False, min_evidence=1),
    )
    kept, adapted = adapt_to_evidence(sections, _profile(chunk_count=0))

    assert _ids(kept) == ["req", "sources"]
    assert "unsupported_insufficient_evidence:req" in adapted
    assert "dropped_insufficient_evidence:opt" in adapted


def test_min_evidence_zero_is_always_met() -> None:
    sections = (_spec("ctx", SectionKind.CONTEXT, required=False, min_evidence=0),)
    kept, adapted = adapt_to_evidence(sections, _profile(chunk_count=0))

    assert _ids(kept) == ["ctx", "sources"]
    assert not [entry for entry in adapted if entry.startswith("dropped")]


# --- COMPARISON needs >= 2 distinct documents ---------------------------------------------


def test_comparison_degrades_to_findings_with_one_document() -> None:
    sections = (_spec("cmp", SectionKind.COMPARISON),)
    kept, adapted = adapt_to_evidence(sections, _profile(distinct_documents=1))

    assert _kinds(kept) == [SectionKind.FINDINGS, SectionKind.SOURCES]
    assert _ids(kept) == ["cmp", "sources"]  # identity preserved, only the kind degrades
    assert kept[0].title_key == "report.section.findings"
    assert "comparison_to_findings:cmp" in adapted


def test_comparison_survives_at_exactly_two_documents() -> None:
    sections = (_spec("cmp", SectionKind.COMPARISON),)
    kept, adapted = adapt_to_evidence(
        sections,
        _profile(distinct_documents=MIN_DOCUMENTS_FOR_COMPARISON),
    )

    assert _kinds(kept) == [SectionKind.COMPARISON, SectionKind.SOURCES]
    assert adapted == ("sources_appended",)  # no degradation, only the mandatory SOURCES


def test_comparison_boundary_zero_documents_degrades() -> None:
    kept, adapted = adapt_to_evidence(
        (_spec("cmp", SectionKind.COMPARISON, min_evidence=0),),
        _profile(chunk_count=0, distinct_documents=0),
    )

    assert _kinds(kept)[0] is SectionKind.FINDINGS
    assert "comparison_to_findings:cmp" in adapted


# --- TIMELINE needs >= 3 dated chunks ------------------------------------------------------


def test_timeline_degrades_to_context_with_two_dated_chunks() -> None:
    sections = (_spec("tl", SectionKind.TIMELINE),)
    kept, adapted = adapt_to_evidence(sections, _profile(chunks_with_dates=2))

    assert _kinds(kept) == [SectionKind.CONTEXT, SectionKind.SOURCES]
    assert kept[0].title_key == "report.section.context"
    assert "timeline_to_context:tl" in adapted


def test_timeline_survives_at_exactly_three_dated_chunks() -> None:
    sections = (_spec("tl", SectionKind.TIMELINE),)
    kept, adapted = adapt_to_evidence(
        sections,
        _profile(chunks_with_dates=MIN_DATED_CHUNKS_FOR_TIMELINE),
    )

    assert _kinds(kept) == [SectionKind.TIMELINE, SectionKind.SOURCES]
    assert adapted == ("sources_appended",)


# --- FIGURES needs >= 1 numeric-dense chunk -----------------------------------------------


def test_optional_figures_dropped_without_numeric_dense_chunk() -> None:
    sections = (_spec("fig", SectionKind.FIGURES, required=False),)
    kept, adapted = adapt_to_evidence(sections, _profile(numeric_dense_chunks=0))

    assert _ids(kept) == ["sources"]
    assert "figures_dropped:fig" in adapted


def test_figures_survives_at_exactly_one_numeric_dense_chunk() -> None:
    sections = (_spec("fig", SectionKind.FIGURES, required=False),)
    kept, adapted = adapt_to_evidence(
        sections,
        _profile(numeric_dense_chunks=MIN_NUMERIC_CHUNKS_FOR_FIGURES),
    )

    assert _ids(kept) == ["fig", "sources"]
    assert adapted == ("sources_appended",)


def test_required_figures_kept_as_unsupported_rather_than_dropped() -> None:
    sections = (_spec("fig", SectionKind.FIGURES, required=True),)
    kept, adapted = adapt_to_evidence(sections, _profile(numeric_dense_chunks=0))

    # The required-section invariant wins: never hide a mandated gap.
    assert _ids(kept) == ["fig", "sources"]
    assert "figures_unsupported:fig" in adapted


# --- SOURCES ------------------------------------------------------------------------------


def test_sources_appended_last_and_required_when_template_has_none() -> None:
    sections = (_spec("overview", SectionKind.EXECUTIVE_SUMMARY),)
    kept, adapted = adapt_to_evidence(sections, _profile())

    assert kept[-1].kind is SectionKind.SOURCES
    assert kept[-1].required is True
    assert kept[-1].min_evidence == 0
    assert "sources_appended" in adapted


def test_optional_template_sources_is_forced_required() -> None:
    sections = (
        _spec("overview", SectionKind.EXECUTIVE_SUMMARY),
        _spec("src", SectionKind.SOURCES, required=False, min_evidence=0),
    )
    kept, adapted = adapt_to_evidence(sections, _profile())

    assert kept[-1].section_id == "src"
    assert kept[-1].required is True
    assert "sources_required:src" in adapted
    assert "sources_appended" not in adapted


def test_misplaced_sources_is_moved_last_and_recorded() -> None:
    sections = (
        _spec("src", SectionKind.SOURCES, min_evidence=0),
        _spec("overview", SectionKind.EXECUTIVE_SUMMARY),
    )
    kept, adapted = adapt_to_evidence(sections, _profile())

    assert _ids(kept) == ["overview", "src"]
    assert "sources_moved_last:src" in adapted


def test_wellplaced_required_sources_records_no_adaptation() -> None:
    sections = (
        _spec("overview", SectionKind.EXECUTIVE_SUMMARY),
        _spec("src", SectionKind.SOURCES, min_evidence=0),
    )
    kept, adapted = adapt_to_evidence(sections, _profile())

    assert _ids(kept) == ["overview", "src"]
    assert adapted == ()


def test_duplicate_sources_sections_are_collapsed_and_recorded() -> None:
    sections = (
        _spec("src", SectionKind.SOURCES, min_evidence=0),
        _spec("src2", SectionKind.SOURCES, min_evidence=0),
    )
    kept, adapted = adapt_to_evidence(sections, _profile())

    assert _ids(kept) == ["src"]
    assert "sources_duplicate_dropped:src2" in adapted


def test_sources_is_never_dropped_for_lack_of_evidence() -> None:
    sections = (_spec("src", SectionKind.SOURCES, required=False, min_evidence=5),)
    kept, _ = adapt_to_evidence(sections, _profile(chunk_count=0))

    assert _ids(kept) == ["src"]
    assert kept[-1].required is True


# --- order and determinism ----------------------------------------------------------------


def test_order_is_preserved_and_dropping_never_reorders_the_remainder() -> None:
    sections = (
        _spec("a", SectionKind.EXECUTIVE_SUMMARY, min_evidence=0),
        _spec("b", SectionKind.APPENDIX, required=False, min_evidence=99),
        _spec("c", SectionKind.FINDINGS, min_evidence=0),
        _spec("d", SectionKind.RECOMMENDATIONS, required=False, min_evidence=99),
        _spec("e", SectionKind.OPEN_QUESTIONS, min_evidence=0),
    )
    kept, _ = adapt_to_evidence(sections, _profile(chunk_count=1))

    assert _ids(kept) == ["a", "c", "e", "sources"]


def test_adaptation_ids_follow_section_order() -> None:
    sections = (
        _spec("fig", SectionKind.FIGURES, required=False),
        _spec("cmp", SectionKind.COMPARISON, min_evidence=0),
    )
    _, adapted = adapt_to_evidence(
        sections,
        _profile(chunk_count=1, numeric_dense_chunks=0, distinct_documents=1),
    )

    assert adapted == ("figures_dropped:fig", "comparison_to_findings:cmp", "sources_appended")


def test_adaptation_is_deterministic_across_repeated_calls() -> None:
    sections = (
        _spec("cmp", SectionKind.COMPARISON),
        _spec("tl", SectionKind.TIMELINE),
        _spec("fig", SectionKind.FIGURES, required=False),
        _spec("opt", SectionKind.APPENDIX, required=False, min_evidence=50),
    )
    profile = _profile(
        chunk_count=2, distinct_documents=1, chunks_with_dates=1, numeric_dense_chunks=0
    )

    first = adapt_to_evidence(sections, profile)
    second = adapt_to_evidence(sections, profile)

    assert first == second


def test_empty_template_still_yields_sources_only() -> None:
    kept, adapted = adapt_to_evidence((), _profile())

    assert _kinds(kept) == [SectionKind.SOURCES]
    assert adapted == ("sources_appended",)


def test_input_sections_are_not_mutated() -> None:
    original = _spec("cmp", SectionKind.COMPARISON)
    sections = (original,)
    adapt_to_evidence(sections, _profile(distinct_documents=1))

    assert original.kind is SectionKind.COMPARISON
    assert original.title_key == "report.section.comparison"


def test_two_profiles_with_identical_statistics_adapt_identically() -> None:
    sections = (_spec("cmp", SectionKind.COMPARISON), _spec("tl", SectionKind.TIMELINE))
    one = _profile(languages=frozenset({"fr"}))
    two = _profile(languages=frozenset({"fr"}))

    assert adapt_to_evidence(sections, one) == adapt_to_evidence(sections, two)

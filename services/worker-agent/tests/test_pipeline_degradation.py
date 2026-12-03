"""Degradation: the outline bends to the evidence that exists, and says so in `adapted`."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest
from docagent_shared.context import RequestContext
from docagent_shared.errors import NoEvidenceError
from docagent_shared.evidence import ScoredChunk
from docagent_shared.report import ReportStructure, SectionKind, SectionStatus
from docagent_shared.subject import Subject

from agents.structurer.selector import LOW_CONFIDENCE_THRESHOLD
from agents.structurer.templates.registry import get_baseline_template
from conftest import FakeEmbeddingPort, FakeLoggerPort, FakeVectorStorePort, FixedClock
from rag.evidence import build_evidence_pack

from . import probes
from .corpus import corpus
from .pipeline import PipelineRun, citation_set, run_pipeline, section_kinds

_AMBIGUOUS = [
    ("fr", probes.SUBJECT_AMBIGUOUS_FR),
    ("ar", probes.SUBJECT_AMBIGUOUS_AR),
    ("en", probes.SUBJECT_AMBIGUOUS_EN),
]


@pytest.fixture
def pipeline(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> Callable[..., PipelineRun]:
    def _run(
        subject_text: str, *, evidence: Sequence[ScoredChunk] = (), **kwargs: Any
    ) -> PipelineRun:
        return run_pipeline(
            subject_text,
            ctx=ctx,
            store=make_store(evidence),
            embedder=fake_embedder,
            logger=fake_logger,
            clock=fixed_clock,
            **kwargs,
        )

    return _run


def _adapted_with(structure: ReportStructure, prefix: str) -> bool:
    return any(str(item).startswith(prefix) for item in structure.adapted)


# ------------------------------------------------- COMPARISON needs two distinct documents


def test_comparison_subject_with_one_document_loses_its_comparison_section(
    pipeline: Callable[..., PipelineRun],
) -> None:
    single_document = corpus([(probes.BODY_FR, "doc-1"), (probes.BODY_FR, "doc-1")])
    run = pipeline(probes.SUBJECT_COMPARE_FR, evidence=single_document)
    assert run.profile.distinct_documents == 1
    assert str(SectionKind.COMPARISON) not in section_kinds(run.structure)


def test_comparison_subject_with_one_document_degrades_to_findings(
    pipeline: Callable[..., PipelineRun],
) -> None:
    single_document = corpus([(probes.BODY_FR, "doc-1"), (probes.BODY_FR, "doc-1")])
    run = pipeline(probes.SUBJECT_COMPARE_FR, evidence=single_document)
    assert str(SectionKind.FINDINGS) in section_kinds(run.structure)
    assert _adapted_with(run.structure, "comparison_to_findings:")


def test_comparison_degradation_still_records_the_subject_intent(
    pipeline: Callable[..., PipelineRun],
) -> None:
    single_document = corpus([(probes.BODY_EN, "doc-1"), (probes.BODY_EN, "doc-1")])
    run = pipeline(probes.SUBJECT_COMPARE_EN, evidence=single_document)
    # The subject still asked to compare: that record must survive the degradation.
    assert run.structure.intent is run.subject.intent


# ------------------------------------------------------- TIMELINE needs three dated chunks


def test_timeline_subject_with_two_dated_chunks_loses_its_timeline_section(
    pipeline: Callable[..., PipelineRun],
) -> None:
    two_dated = corpus(
        [
            (probes.DATED_BODY_FR, "doc-1"),
            (probes.DATED_BODY_FR, "doc-2"),
            (probes.BODY_FR, "doc-2"),
        ],
    )
    run = pipeline(probes.SUBJECT_TIMELINE_FR, evidence=two_dated)
    assert run.profile.chunks_with_dates == 2
    assert str(SectionKind.TIMELINE) not in section_kinds(run.structure)


def test_timeline_subject_with_two_dated_chunks_degrades_to_context(
    pipeline: Callable[..., PipelineRun],
) -> None:
    two_dated = corpus(
        [
            (probes.DATED_BODY_EN, "doc-1"),
            (probes.DATED_BODY_EN, "doc-2"),
            (probes.BODY_EN, "doc-2"),
        ],
    )
    run = pipeline(probes.SUBJECT_TIMELINE_EN, evidence=two_dated)
    assert str(SectionKind.CONTEXT) in section_kinds(run.structure)
    assert _adapted_with(run.structure, "timeline_to_context:")


# ------------------------------------------------------------------- the confidence gate


@pytest.mark.parametrize(("language", "subject_text"), _AMBIGUOUS)
def test_an_ambiguous_subject_scores_below_the_confidence_gate(
    pipeline: Callable[..., PipelineRun], language: str, subject_text: str
) -> None:
    run = pipeline(subject_text, evidence=corpus([(probes.BODY_EN, "doc-1")]))
    assert run.subject.confidence < LOW_CONFIDENCE_THRESHOLD


@pytest.mark.parametrize(("language", "subject_text"), _AMBIGUOUS)
def test_an_ambiguous_subject_takes_the_baseline_template(
    pipeline: Callable[..., PipelineRun], language: str, subject_text: str
) -> None:
    run = pipeline(subject_text, evidence=corpus([(probes.BODY_EN, "doc-1")]))
    assert run.structure.template_id == get_baseline_template().template_id


@pytest.mark.parametrize(("language", "subject_text"), _AMBIGUOUS)
def test_the_confidence_gate_is_recorded_for_the_reviewer(
    pipeline: Callable[..., PipelineRun], language: str, subject_text: str
) -> None:
    run = pipeline(subject_text, evidence=corpus([(probes.BODY_EN, "doc-1")]))
    assert "low_confidence_baseline" in run.structure.adapted


# ------------------------------------------------------------------------- zero evidence


def test_zero_evidence_still_produces_a_report(pipeline: Callable[..., PipelineRun]) -> None:
    run = pipeline(probes.SUBJECT_SUMMARIZE_FR, evidence=())
    assert run.no_evidence is True
    assert len(run.report.sections) >= 1


def test_zero_evidence_keeps_every_required_section(pipeline: Callable[..., PipelineRun]) -> None:
    run = pipeline(probes.SUBJECT_SUMMARIZE_FR, evidence=())
    required = [spec.section_id for spec in run.structure.sections if spec.required]
    rendered = [section.spec.section_id for section in run.report.sections]
    assert required
    assert set(required) <= set(rendered)


def test_zero_evidence_marks_every_section_unsupported(
    pipeline: Callable[..., PipelineRun],
) -> None:
    run = pipeline(probes.SUBJECT_SUMMARIZE_FR, evidence=())
    assert {section.status for section in run.report.sections} == {SectionStatus.UNSUPPORTED}


def test_zero_evidence_invents_no_citation(pipeline: Callable[..., PipelineRun]) -> None:
    run = pipeline(probes.SUBJECT_SUMMARIZE_FR, evidence=())
    assert citation_set(run.report) == set()


def test_zero_evidence_always_keeps_the_sources_section(
    pipeline: Callable[..., PipelineRun],
) -> None:
    run = pipeline(probes.SUBJECT_SUMMARIZE_FR, evidence=())
    assert run.structure.sections[-1].kind is SectionKind.SOURCES


def test_packing_zero_evidence_fails_closed(
    make_subject: Callable[..., Subject], fixed_clock: FixedClock
) -> None:
    # Pinned next to the report behaviour above so the contract conflict stays visible: the pack
    # fails closed, and the pipeline is what turns that into an UNSUPPORTED report.
    with pytest.raises(NoEvidenceError):
        build_evidence_pack(make_subject(), [], corpus_id="corpus-main", clock=fixed_clock)

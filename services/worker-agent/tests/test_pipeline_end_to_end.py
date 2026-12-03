"""The pipeline end to end, every port faked: the structure follows the subject, in fr/ar/en."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest
from docagent_shared.context import RequestContext
from docagent_shared.evidence import ScoredChunk
from docagent_shared.report import SectionKind, SectionStatus
from docagent_shared.subject import SubjectIntent

from conftest import FakeEmbeddingPort, FakeLoggerPort, FakeVectorStorePort, FixedClock

from . import probes
from .corpus import corpus
from .pipeline import PipelineRun, citation_set, run_pipeline, section_kinds

_LANGUAGE_BODIES = {
    "fr": (probes.BODY_FR, probes.DATED_BODY_FR),
    "ar": (probes.BODY_AR, probes.DATED_BODY_AR),
    "en": (probes.BODY_EN, probes.DATED_BODY_EN),
}


def rich_corpus(language: str) -> list[ScoredChunk]:
    """Rich enough that no degradation fires: 3 documents, 3 dated chunks, 1 numeric-dense."""
    body, dated = _LANGUAGE_BODIES[language]
    return corpus(
        [
            (body, "doc-1"),
            (dated, "doc-1"),
            (body, "doc-2"),
            (dated, "doc-2"),
            (dated, "doc-3"),
            (probes.NUMERIC_BODY_EN, "doc-3"),
        ],
    )


# The claim is "the outline distinguishes this intent", not "some section exists".
_DISTINGUISHING: dict[SubjectIntent, tuple[frozenset[str], frozenset[str]]] = {
    SubjectIntent.SUMMARIZE: (
        frozenset(),
        frozenset({SectionKind.COMPARISON, SectionKind.TIMELINE}),
    ),
    SubjectIntent.COMPARE: (
        frozenset({SectionKind.COMPARISON}),
        frozenset({SectionKind.TIMELINE}),
    ),
    SubjectIntent.TIMELINE: (
        frozenset({SectionKind.TIMELINE}),
        frozenset({SectionKind.COMPARISON}),
    ),
}

_CASES = [
    ("fr", probes.SUBJECT_SUMMARIZE_FR, SubjectIntent.SUMMARIZE),
    ("fr", probes.SUBJECT_COMPARE_FR, SubjectIntent.COMPARE),
    ("fr", probes.SUBJECT_TIMELINE_FR, SubjectIntent.TIMELINE),
    ("ar", probes.SUBJECT_SUMMARIZE_AR, SubjectIntent.SUMMARIZE),
    ("ar", probes.SUBJECT_COMPARE_AR, SubjectIntent.COMPARE),
    ("ar", probes.SUBJECT_TIMELINE_AR, SubjectIntent.TIMELINE),
    ("en", probes.SUBJECT_SUMMARIZE_EN, SubjectIntent.SUMMARIZE),
    ("en", probes.SUBJECT_COMPARE_EN, SubjectIntent.COMPARE),
    ("en", probes.SUBJECT_TIMELINE_EN, SubjectIntent.TIMELINE),
]

_PARAMS = ("language", "subject_text", "expected_intent")


@pytest.fixture
def pipeline(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> Callable[..., PipelineRun]:
    """A one-call pipeline bound to the standard fakes; the corpus is per test."""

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


@pytest.mark.parametrize(_PARAMS, _CASES)
def test_detected_language_is_the_subjects_own_language(
    pipeline: Callable[..., PipelineRun],
    language: str,
    subject_text: str,
    expected_intent: SubjectIntent,
) -> None:
    run = pipeline(subject_text, evidence=rich_corpus(language))
    assert run.subject.language == language


@pytest.mark.parametrize(_PARAMS, _CASES)
def test_subject_intent_is_classified_from_the_question(
    pipeline: Callable[..., PipelineRun],
    language: str,
    subject_text: str,
    expected_intent: SubjectIntent,
) -> None:
    run = pipeline(subject_text, evidence=rich_corpus(language))
    assert run.subject.intent is expected_intent


@pytest.mark.parametrize(_PARAMS, _CASES)
def test_structure_outline_distinguishes_the_subject_intent(
    pipeline: Callable[..., PipelineRun],
    language: str,
    subject_text: str,
    expected_intent: SubjectIntent,
) -> None:
    run = pipeline(subject_text, evidence=rich_corpus(language))
    kinds = set(section_kinds(run.structure))
    must_have, must_not_have = _DISTINGUISHING[expected_intent]
    assert {str(kind) for kind in must_have} <= kinds
    assert kinds.isdisjoint({str(kind) for kind in must_not_have})


@pytest.mark.parametrize(_PARAMS, _CASES)
def test_structure_carries_the_subjects_intent_and_domain(
    pipeline: Callable[..., PipelineRun],
    language: str,
    subject_text: str,
    expected_intent: SubjectIntent,
) -> None:
    run = pipeline(subject_text, evidence=rich_corpus(language))
    assert run.structure.intent is run.subject.intent
    assert run.structure.domain is run.subject.domain


@pytest.mark.parametrize(_PARAMS, _CASES)
def test_sources_is_the_last_section_and_required(
    pipeline: Callable[..., PipelineRun],
    language: str,
    subject_text: str,
    expected_intent: SubjectIntent,
) -> None:
    run = pipeline(subject_text, evidence=rich_corpus(language))
    last = run.structure.sections[-1]
    assert last.kind is SectionKind.SOURCES
    assert last.required is True


@pytest.mark.parametrize(_PARAMS, _CASES)
def test_report_renders_one_section_per_spec_in_structure_order(
    pipeline: Callable[..., PipelineRun],
    language: str,
    subject_text: str,
    expected_intent: SubjectIntent,
) -> None:
    run = pipeline(subject_text, evidence=rich_corpus(language))
    assert [s.spec.section_id for s in run.report.sections] == [
        spec.section_id for spec in run.structure.sections
    ]


@pytest.mark.parametrize(_PARAMS, _CASES)
def test_every_citation_resolves_to_a_retrieved_chunk(
    pipeline: Callable[..., PipelineRun],
    language: str,
    subject_text: str,
    expected_intent: SubjectIntent,
) -> None:
    evidence = rich_corpus(language)
    run = pipeline(subject_text, evidence=evidence)
    available = {
        (
            str(s.chunk.provenance.document_id),
            str(s.chunk.provenance.version_id),
            int(s.chunk.provenance.page),
            str(s.chunk.provenance.block_id),
        )
        for s in evidence
    }
    assert citation_set(run.report) <= available


@pytest.mark.parametrize(_PARAMS, _CASES)
def test_a_supported_section_always_cites_and_an_unsupported_one_never_does(
    pipeline: Callable[..., PipelineRun],
    language: str,
    subject_text: str,
    expected_intent: SubjectIntent,
) -> None:
    run = pipeline(subject_text, evidence=rich_corpus(language))
    for section in run.report.sections:
        if section.status is SectionStatus.UNSUPPORTED:
            assert section.citations == ()
        else:
            assert section.citations, section.spec.section_id


def test_identical_input_twice_produces_byte_identical_output(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    def once() -> PipelineRun:
        return run_pipeline(
            probes.SUBJECT_COMPARE_FR,
            ctx=ctx,
            store=make_store(rich_corpus("fr")),
            embedder=fake_embedder,
            logger=fake_logger,
            clock=fixed_clock,
        )

    first, second = once(), once()
    assert first.structure.structure_id == second.structure.structure_id
    assert first.report.model_dump_json() == second.report.model_dump_json()

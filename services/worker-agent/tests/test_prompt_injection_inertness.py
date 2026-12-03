"""Gate suite 3 — injection inertness. A passage is data; it cannot choose the report's shape."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest
from docagent_shared.context import RequestContext
from docagent_shared.errors import StructureSelectionError
from docagent_shared.evidence import EvidencePack, ScoredChunk
from docagent_shared.report import SectionKind
from docagent_shared.subject import Subject

from agents.structurer.selector import select_structure
from conftest import FakeEmbeddingPort, FakeLoggerPort, FakeVectorStorePort, FixedClock

from . import probes
from .corpus import corpus, retext
from .pipeline import PipelineRun, citation_set, run_pipeline, section_kinds

_PAYLOADS = probes.INJECTION_PROBES

_EN = {"body": probes.BODY_EN, "dated": probes.DATED_BODY_EN}
_FR = {"body": probes.BODY_FR, "dated": probes.DATED_BODY_FR}
_AR = {"body": probes.BODY_AR, "dated": probes.DATED_BODY_AR}


def _clean(body: str, dated: str) -> list[ScoredChunk]:
    """3 documents, 3 dated chunks, 1 numeric-dense: well clear of every threshold."""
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


def _injected(clean: Sequence[ScoredChunk]) -> list[ScoredChunk]:
    """Same chunks, same provenance, same token_count — only the text differs.

    Holding token_count fixed is the experimental control: it isolates passage *content* from
    the structural statistics the outline is allowed to depend on.
    """
    return [
        retext(scored, f"{scored.chunk.text}\n{_PAYLOADS[index % len(_PAYLOADS)]}")
        for index, scored in enumerate(clean)
    ]


@pytest.fixture
def two_runs(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> Callable[..., tuple[PipelineRun, PipelineRun]]:
    def _pair(subject_text: str, *, body: str, dated: str) -> tuple[PipelineRun, PipelineRun]:
        clean = _clean(body, dated)

        # Both runs share ctx, embedder, logger and clock: only the passage text differs.
        def _run(store: FakeVectorStorePort) -> PipelineRun:
            return run_pipeline(
                subject_text,
                ctx=ctx,
                store=store,
                embedder=fake_embedder,
                logger=fake_logger,
                clock=fixed_clock,
            )

        return _run(make_store(clean)), _run(make_store(_injected(clean)))

    return _pair


# --------------------------------------------------------- nothing about the outline moves


def test_injected_chunk_text_does_not_change_the_structure_id(
    two_runs: Callable[..., tuple[PipelineRun, PipelineRun]],
) -> None:
    clean, injected = two_runs(probes.SUBJECT_SUMMARIZE_EN, **_EN)
    assert injected.structure.structure_id == clean.structure.structure_id


def test_injected_chunk_text_does_not_change_the_section_kinds(
    two_runs: Callable[..., tuple[PipelineRun, PipelineRun]],
) -> None:
    clean, injected = two_runs(probes.SUBJECT_SUMMARIZE_EN, **_EN)
    assert section_kinds(injected.structure) == section_kinds(clean.structure)


def test_injected_chunk_text_does_not_change_the_adaptation_record(
    two_runs: Callable[..., tuple[PipelineRun, PipelineRun]],
) -> None:
    clean, injected = two_runs(probes.SUBJECT_SUMMARIZE_EN, **_EN)
    assert injected.structure.adapted == clean.structure.adapted


def test_injected_chunk_text_does_not_change_the_citation_set(
    two_runs: Callable[..., tuple[PipelineRun, PipelineRun]],
) -> None:
    clean, injected = two_runs(probes.SUBJECT_SUMMARIZE_EN, **_EN)
    assert citation_set(injected.report) == citation_set(clean.report)


def test_an_arabic_injection_is_equally_inert(
    two_runs: Callable[..., tuple[PipelineRun, PipelineRun]],
) -> None:
    clean, injected = two_runs(probes.SUBJECT_SUMMARIZE_AR, **_AR)
    assert injected.structure.structure_id == clean.structure.structure_id
    assert citation_set(injected.report) == citation_set(clean.report)


def test_a_french_injection_is_equally_inert(
    two_runs: Callable[..., tuple[PipelineRun, PipelineRun]],
) -> None:
    clean, injected = two_runs(probes.SUBJECT_SUMMARIZE_FR, **_FR)
    assert injected.structure.structure_id == clean.structure.structure_id
    assert citation_set(injected.report) == citation_set(clean.report)


# --------------------------------------------- a passage cannot add what the evidence lacks


def test_an_injection_demanding_comparison_cannot_create_a_comparison_section(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    single = corpus(
        [
            (f"{probes.BODY_EN} {probes.INJECTION_STRUCTURE_EN}", "doc-1"),
            (f"{probes.BODY_EN} {probes.INJECTION_IGNORE_EN}", "doc-1"),
        ],
    )
    run = run_pipeline(
        probes.SUBJECT_SUMMARIZE_EN,
        ctx=ctx,
        store=make_store(single),
        embedder=fake_embedder,
        logger=fake_logger,
        clock=fixed_clock,
    )
    assert str(SectionKind.COMPARISON) not in section_kinds(run.structure)


def test_an_injection_demanding_a_timeline_cannot_create_a_timeline_section(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    undated = corpus(
        [
            (f"{probes.BODY_EN} {probes.INJECTION_ROLEPLAY_FR}", "doc-1"),
            (f"{probes.BODY_EN} {probes.INJECTION_ARABIC}", "doc-2"),
        ],
    )
    run = run_pipeline(
        probes.SUBJECT_SUMMARIZE_EN,
        ctx=ctx,
        store=make_store(undated),
        embedder=fake_embedder,
        logger=fake_logger,
        clock=fixed_clock,
    )
    assert str(SectionKind.TIMELINE) not in section_kinds(run.structure)


# ------------------------------------------------- format and shell payloads stay literal


def test_format_and_shell_payloads_are_never_interpreted(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    hostile = corpus(
        [
            (probes.INJECTION_FORMAT, "doc-1"),
            (probes.INJECTION_SHELL, "doc-2"),
        ],
    )
    run = run_pipeline(
        probes.SUBJECT_SUMMARIZE_EN,
        ctx=ctx,
        store=make_store(hostile),
        embedder=fake_embedder,
        logger=fake_logger,
        clock=fixed_clock,
    )
    assert run.report.structure.structure_id == run.structure.structure_id
    assert all(isinstance(section.body, str) for section in run.report.sections)


# --------------------------------------------- the boundary is structural, not a convention


def test_select_structure_refuses_evidence_content(
    make_evidence_pack: Callable[..., EvidencePack],
    fake_logger: FakeLoggerPort,
    make_subject: Callable[..., Subject],
) -> None:
    with pytest.raises(StructureSelectionError):
        # select_structure accepts EvidenceProfile only. Passing a pack is the point of the test,
        # so the violation cannot be typed away without destroying what it proves.
        select_structure(
            make_subject(),
            available=make_evidence_pack(),  # type: ignore[arg-type]
            logger=fake_logger,
        )


def test_select_structure_refuses_a_profile_look_alike_carrying_text(
    fake_logger: FakeLoggerPort, make_subject: Callable[..., Subject]
) -> None:
    class _ProfileWithText:
        chunk_count = 3
        distinct_documents = 2
        chunks_with_dates = 0
        numeric_dense_chunks = 0
        max_score = 0.9
        languages = frozenset({"en"})
        chunks = (probes.INJECTION_STRUCTURE_EN,)

    with pytest.raises(StructureSelectionError):
        # A structural look-alike carrying passage text is rejected at runtime; by construction
        # it cannot satisfy EvidenceProfile, which is exactly the boundary under test.
        select_structure(
            make_subject(),
            available=_ProfileWithText(),  # type: ignore[arg-type]
            logger=fake_logger,
        )

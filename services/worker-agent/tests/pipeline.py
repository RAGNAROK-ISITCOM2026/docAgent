"""The one place the integration suite wires the five modules together.

Signatures below are the ones the modules actually declare (read from the landed code, not
guessed). If a worker changes one, this file is the single fix:

    analyse_subject(text, *, language=None)                                 -> Subject
    retrieve(subject, *, ctx, embedder, store, top_k, min_score, logger,
             corpus_policy=None)                                           -> list[ScoredChunk]
    build_evidence_pack(subject, chunks, *, corpus_id, clock,
                        truncated=False)                                    -> EvidencePack
    profile_evidence(pack)                                                  -> EvidenceProfile
    select_structure(subject, *, available, logger)                         -> ReportStructure
    render_report(structure, pack, *, ctx, clock, logger, generator=None)   -> Report

Zero evidence reaches the report as an empty pack, not as an error: `build_evidence_pack` fails
closed by default and the report path opts in with `allow_empty=True`. The absence of evidence is
a finding a reviewer must see, so it is modelled as a state rather than caught as an exception.
The fail-closed default is pinned separately by `rag/tests/test_evidence.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from docagent_shared.context import RequestContext
from docagent_shared.evidence import EvidencePack

from agents.structurer.selector import select_structure
from agents.structurer.subject import analyse_subject
from export.report import render_report
from rag.evidence import build_evidence_pack, profile_evidence
from rag.filters import CorpusPolicy
from rag.retrieval import assert_tenant_isolation, retrieve

__all__ = [
    "PipelineRun",
    "analyse_subject",
    "assert_tenant_isolation",
    "build_corpus_policy",
    "citation_set",
    "run_pipeline",
    "section_ids",
    "section_kinds",
    "select_structure",
]


def build_corpus_policy(ctx: RequestContext, **overrides: Any) -> CorpusPolicy:
    """A corpus the tenant has enabled for RAG, with a legal basis and a purpose."""
    defaults: dict[str, Any] = {
        "corpus_id": ctx.corpus_id,
        "legal_basis": "contract",
        "purpose": "report_generation_test",
        "rag_enabled": True,
    }
    return CorpusPolicy(**(defaults | overrides))


@dataclass(frozen=True)
class PipelineRun:
    """Every intermediate value, so a test can assert at the stage it cares about."""

    subject: Any
    chunks: Sequence[Any]
    pack: EvidencePack
    profile: Any
    structure: Any
    report: Any
    no_evidence: bool


def run_pipeline(
    subject_text: str,
    *,
    ctx: RequestContext,
    store: Any,
    embedder: Any,
    logger: Any,
    clock: Any,
    language: str | None = None,
    top_k: int = 12,
    min_score: float = 0.0,
    corpus_policy: CorpusPolicy | None = None,
) -> PipelineRun:
    """analyse_subject -> retrieve -> profile_evidence -> select_structure -> render_report."""
    policy = corpus_policy if corpus_policy is not None else build_corpus_policy(ctx)
    subject = analyse_subject(subject_text, language=language)
    chunks = retrieve(
        subject,
        ctx=ctx,
        embedder=embedder,
        store=store,
        top_k=top_k,
        min_score=min_score,
        logger=logger,
        corpus_policy=policy,
    )
    # Zero evidence is an outcome, not a failure: a required section rendered UNSUPPORTED is
    # itself a finding, so the report path opts in rather than catching the fail-closed default.
    pack = build_evidence_pack(
        subject, chunks, corpus_id=ctx.corpus_id, clock=clock, allow_empty=True
    )
    no_evidence = pack.is_empty
    profile = profile_evidence(pack)
    structure = select_structure(subject, available=profile, logger=logger)
    report = render_report(structure, pack, ctx=ctx, clock=clock, logger=logger)
    return PipelineRun(
        subject=subject,
        chunks=list(chunks),
        pack=pack,
        profile=profile,
        structure=structure,
        report=report,
        no_evidence=no_evidence,
    )


def section_kinds(structure: Any) -> list[str]:
    return [str(spec.kind) for spec in structure.sections]


def section_ids(structure: Any) -> list[str]:
    return [spec.section_id for spec in structure.sections]


def citation_set(report: Any) -> set[tuple[str, str, int, str]]:
    """Citations as a comparable set: document, version, page, block."""
    return {
        (str(c.document_id), str(c.version_id), int(c.page), str(c.block_id))
        for section in report.sections
        for c in section.citations
    }

"""Thin node adapters: analyse -> retrieve -> profile -> select -> render -> review gate.

No business logic lives here. Every real computation is an injected port implemented by another
module, so this file stays importable with no network and no optional dependency.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from docagent_shared.context import RequestContext
from docagent_shared.evidence import EvidencePack, EvidenceProfile
from docagent_shared.ports import ClockPort, EmbeddingPort, LoggerPort, VectorStorePort
from docagent_shared.report import Report, ReportStructure
from docagent_shared.subject import Subject

from .errors import PlanValidationError, RunToolCallLimitExceeded
from .state import NodeOutcome, RunStatus, SupervisorState

if TYPE_CHECKING:  # rag internals are only touched at the adapter boundary, never by a node
    from rag.filters import CorpusPolicy


@runtime_checkable
class AnalyseSubjectPort(Protocol):
    def __call__(self, text: str, *, language: str | None = None) -> Subject: ...


@runtime_checkable
class RetrievePort(Protocol):
    """ACL and tenant filter are enforced inside this port, before and after retrieval."""

    def __call__(self, subject: Subject, *, ctx: RequestContext, top_k: int) -> EvidencePack: ...


@runtime_checkable
class QueryResolverPort(Protocol):
    """Turns a static `structurer.query.*` key into retrieval terms in the subject's language."""

    def __call__(self, key: str, *, language: str) -> tuple[str, ...]: ...


@runtime_checkable
class RefineEvidencePort(Protocol):
    """Runs one filtered search per resolved query and merges the results into the pack."""

    def __call__(
        self,
        pack: EvidencePack,
        *,
        subject: Subject,
        query_terms: Mapping[str, tuple[str, ...]],
        ctx: RequestContext,
        top_k: int,
    ) -> EvidencePack: ...


@runtime_checkable
class SectionAssignmentPort(Protocol):
    """Freezes the per-section evidence plan into the pack, so `for_section` is not the whole pack."""

    def __call__(
        self, pack: EvidencePack, section_ids: Sequence[str], *, per_section: int | None = None
    ) -> EvidencePack: ...


@runtime_checkable
class ProfileEvidencePort(Protocol):
    def __call__(self, pack: EvidencePack) -> EvidenceProfile: ...


@runtime_checkable
class SelectStructurePort(Protocol):
    def __call__(
        self, subject: Subject, *, available: EvidenceProfile, logger: LoggerPort
    ) -> ReportStructure: ...


@runtime_checkable
class RenderReportPort(Protocol):
    def __call__(
        self, structure: ReportStructure, *, pack: EvidencePack, ctx: RequestContext
    ) -> Report: ...


@dataclass(frozen=True, slots=True)
class Ports:
    """Everything the graph is allowed to call. No node constructs a client of its own."""

    analyse_subject: AnalyseSubjectPort
    retrieve: RetrievePort
    profile_evidence: ProfileEvidencePort
    select_structure: SelectStructurePort
    resolve_query_terms: QueryResolverPort
    refine_evidence: RefineEvidencePort
    with_section_assignments: SectionAssignmentPort
    render_report: RenderReportPort
    logger: LoggerPort
    clock: ClockPort
    monotonic: Callable[[], float] = field(default=time.monotonic)


def default_ports(
    *,
    logger: LoggerPort,
    clock: ClockPort,
    embedder: EmbeddingPort,
    store: VectorStorePort,
    min_score: float,
    max_evidence_chunks: int,
    max_evidence_tokens: int,
    corpus_policy: CorpusPolicy | None = None,
) -> Ports:
    """Bind the real implementations. Imported lazily: importing this module stays side-effect free."""
    from agents.structurer.lexicons import resolve_query_terms
    from agents.structurer.selector import select_structure
    from agents.structurer.subject import analyse_subject
    from export.report import render_report
    from rag.budget import apply_budget
    from rag.evidence import (
        build_evidence_pack,
        profile_evidence,
        with_section_assignments,
    )
    from rag.reranking import rerank
    from rag.retrieval import retrieve

    def retrieve_pack(subject: Subject, *, ctx: RequestContext, top_k: int) -> EvidencePack:
        # retrieve -> rerank -> budget -> pack, so the node stays a single call.
        candidates = retrieve(
            subject,
            ctx=ctx,
            embedder=embedder,
            store=store,
            top_k=top_k,
            min_score=min_score,
            logger=logger,
            corpus_policy=corpus_policy,
        )
        ranked = rerank(candidates, subject, logger=logger)
        kept, truncated = apply_budget(
            ranked, max_chunks=max_evidence_chunks, max_tokens=max_evidence_tokens
        )
        # allow_empty: zero evidence is an outcome the report must state, not a failure.
        return build_evidence_pack(
            subject,
            kept,
            corpus_id=ctx.corpus_id,
            clock=clock,
            truncated=truncated,
            allow_empty=True,
        )

    def refine_evidence(
        pack: EvidencePack,
        *,
        subject: Subject,
        query_terms: Mapping[str, tuple[str, ...]],
        ctx: RequestContext,
        top_k: int,
    ) -> EvidencePack:
        merged = {scored.chunk.chunk_id: scored for scored in pack.chunks}
        for _key, terms in sorted(query_terms.items()):  # sorted: same input, same pack
            # A derived subject carries the lexicon terms as the query. The terms are authored,
            # never document-derived, so retrieved content still cannot steer retrieval.
            refined = subject.model_copy(update={"text": " ".join(terms), "entities": terms})
            for scored in retrieve(
                refined,
                ctx=ctx,
                embedder=embedder,
                store=store,
                top_k=top_k,
                min_score=min_score,
                logger=logger,
                corpus_policy=corpus_policy,
            ):
                merged.setdefault(scored.chunk.chunk_id, scored)

        candidates = sorted(merged.values(), key=lambda s: (-s.score, s.chunk.chunk_id))
        # Reranked against the real question, not the refinement terms.
        ranked = rerank(candidates, subject, logger=logger)
        kept, truncated = apply_budget(
            ranked, max_chunks=max_evidence_chunks, max_tokens=max_evidence_tokens
        )
        return build_evidence_pack(
            subject,
            kept,
            corpus_id=ctx.corpus_id,
            clock=clock,
            truncated=truncated or pack.truncated,
            allow_empty=True,
        )

    def render(structure: ReportStructure, *, pack: EvidencePack, ctx: RequestContext) -> Report:
        return render_report(structure, pack, ctx=ctx, clock=clock, logger=logger)

    return Ports(
        analyse_subject=analyse_subject,
        retrieve=retrieve_pack,
        profile_evidence=profile_evidence,
        select_structure=select_structure,
        resolve_query_terms=resolve_query_terms,
        refine_evidence=refine_evidence,
        with_section_assignments=with_section_assignments,
        render_report=render,
        logger=logger,
        clock=clock,
    )


# A SectionSpec.evidence_query is a static i18n key (`structurer.query.*`), not a question.
# Sent to the store it matches nothing and returns zero evidence with no error at all.
UNRESOLVED_QUERY_KEY = re.compile(r"^structurer\.query\.")


def assert_query_resolved(value: str | None) -> None:
    """Refuse an unresolved template query key: a silent zero-recall search is worse than a stop."""
    if value is not None and UNRESOLVED_QUERY_KEY.match(value.strip()):
        raise PlanValidationError("unresolved_evidence_query_key")


@dataclass(frozen=True, slots=True)
class NodeResult:
    state: SupervisorState
    outcome: NodeOutcome


def _require[T](value: T | None, code: str) -> T:
    """A missing predecessor output is a graph invariant breach, not a recoverable state."""
    if value is None:
        raise PlanValidationError(code)
    return value


def analyse_subject_node(state: SupervisorState, ports: Ports) -> NodeResult:
    subject = ports.analyse_subject(state.request.subject_text, language=state.request.language)
    return NodeResult(state.advance(subject=subject), NodeOutcome.OK)


def retrieve_node(state: SupervisorState, ports: Ports) -> NodeResult:
    subject = _require(state.subject, "retrieve_without_subject")
    # Defence in depth: rag.retrieval raises on this too, but the graph must not even try.
    assert_query_resolved(subject.text)
    _spend_tool_calls(state, 1)
    pack = ports.retrieve(subject, ctx=state.ctx, top_k=state.request.top_k)
    return NodeResult(
        state.advance(evidence=pack, tool_calls_used=state.tool_calls_used + 1), NodeOutcome.OK
    )


def profile_evidence_node(state: SupervisorState, ports: Ports) -> NodeResult:
    pack = _require(state.evidence, "profile_without_evidence")
    profile = ports.profile_evidence(pack)
    return NodeResult(state.advance(profile=profile), NodeOutcome.OK)


def select_structure_node(state: SupervisorState, ports: Ports) -> NodeResult:
    subject = _require(state.subject, "select_without_subject")
    # Only the subject and the numeric EvidenceProfile reach the selector: passage text cannot
    # influence the structure, so a document cannot steer the outline.
    profile = _require(state.profile, "select_without_profile")
    structure = ports.select_structure(subject, available=profile, logger=ports.logger)
    return NodeResult(state.advance(structure=structure), NodeOutcome.OK)


def _spend_tool_calls(state: SupervisorState, count: int) -> None:
    """Refuse a search the run cannot afford; a skipped search would be silent zero recall."""
    if state.tool_calls_used + count > state.limits.max_tool_calls:
        raise RunToolCallLimitExceeded("agent_max_tool_calls_reached")


def refine_section_evidence_node(state: SupervisorState, ports: Ports) -> NodeResult:
    """Resolve each section's `evidence_query` key, then search with the resolved terms.

    Structural, not a plan step. One search per *distinct* key, so sections sharing a key share a
    search, and the whole set is charged against AGENT_MAX_TOOL_CALLS before anything runs.
    """
    structure = _require(state.structure, "refine_without_structure")
    subject = _require(state.subject, "refine_without_subject")
    pack = _require(state.evidence, "refine_without_evidence")

    keys = sorted({spec.evidence_query for spec in structure.sections if spec.evidence_query})
    if not keys:
        return NodeResult(state, NodeOutcome.OK)

    _spend_tool_calls(state, len(keys))

    query_terms: dict[str, tuple[str, ...]] = {}
    for key in keys:
        terms = ports.resolve_query_terms(key, language=subject.language)
        if not terms:
            raise PlanValidationError("empty_resolved_query_terms")
        # Resolve first, then assert nothing key-shaped survived: a raw key reaching the store is
        # the silent zero-recall failure the guard exists for.
        for term in terms:
            assert_query_resolved(term)
        query_terms[key] = terms

    refined = ports.refine_evidence(
        pack,
        subject=subject,
        query_terms=query_terms,
        ctx=state.ctx,
        top_k=state.request.top_k,
    )
    ports.logger.info(
        "graph.evidence_refined",
        query_count=len(query_terms),
        chunk_count_before=len(pack.chunks),
        chunk_count_after=len(refined.chunks),
        **state.log_fields(),
    )
    return NodeResult(
        state.advance(evidence=refined, tool_calls_used=state.tool_calls_used + len(query_terms)),
        NodeOutcome.OK,
    )


def plan_section_evidence_node(state: SupervisorState, ports: Ports) -> NodeResult:
    """Assign evidence per section before rendering.

    Structural, not a plan step: without assignments `EvidencePack.for_section` falls back to the
    whole ranked pack, so every section would cite everything. Runs after the refinement node, so
    the assignment covers the refined pack.
    """
    structure = _require(state.structure, "plan_evidence_without_structure")
    pack = _require(state.evidence, "plan_evidence_without_evidence")
    assigned = ports.with_section_assignments(
        pack,
        [spec.section_id for spec in structure.sections],
        per_section=state.request.per_section_evidence,
    )
    return NodeResult(state.advance(evidence=assigned), NodeOutcome.OK)


def render_report_node(state: SupervisorState, ports: Ports) -> NodeResult:
    structure = _require(state.structure, "render_without_structure")
    pack = _require(state.evidence, "render_without_evidence")
    report = ports.render_report(structure, pack=pack, ctx=state.ctx)
    return NodeResult(state.advance(report=report), NodeOutcome.OK)


def review_gate_node(state: SupervisorState, ports: Ports) -> NodeResult:
    """Terminal node. It halts for a person; it never approves on anyone's behalf.

    The requirement is read from the policy snapshot OR the plan, so a tampered plan cannot
    auto-approve: the gate is part of the graph, not a plan step the Decision Maker can drop.
    """
    _require(state.report, "review_without_report")
    reason_key = state.plan.review_reason_key or "review.reason.policy_imposed"

    if state.policy.review_required or state.plan.review_required:
        halted = state.advance(status=RunStatus.AWAITING_REVIEW, review_reason_key=reason_key)
        ports.logger.info("graph.review_required", **halted.log_fields())
        return NodeResult(halted, NodeOutcome.HALT_FOR_REVIEW)

    return NodeResult(state.advance(status=RunStatus.COMPLETED), NodeOutcome.OK)


Node = Callable[[SupervisorState, Ports], NodeResult]

REFINE_SECTION_EVIDENCE = "refine_section_evidence"
PLAN_SECTION_EVIDENCE = "plan_section_evidence"
REVIEW_GATE = "review_gate"

# The structural nodes are appended by the graph, never selected by a plan: query resolution and
# evidence assignment are invariants of rendering, and the review gate is policy enforcement.
NODE_REGISTRY: Mapping[str, Node] = {
    "analyse_subject": analyse_subject_node,
    "retrieve": retrieve_node,
    "profile_evidence": profile_evidence_node,
    "select_structure": select_structure_node,
    REFINE_SECTION_EVIDENCE: refine_section_evidence_node,
    PLAN_SECTION_EVIDENCE: plan_section_evidence_node,
    "render_report": render_report_node,
    REVIEW_GATE: review_gate_node,
}

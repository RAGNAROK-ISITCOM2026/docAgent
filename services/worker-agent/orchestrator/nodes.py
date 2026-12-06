"""Thin node adapters for every step a plan may select, plus the structural nodes it may not.

No business logic lives here. Every real computation is an injected port implemented by another
module, so this file stays importable with no network and no optional dependency.

The agent steps are adapters over `agents.base.runtime.run_agent`, never over an agent function
directly: the contract, the limit clamp, the tool budget and the Tool Broker all live inside
`run_agent`, and a node that called `analyze()` or `audit()` itself would bypass all four.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

from docagent_shared.context import RequestContext
from docagent_shared.evidence import EvidencePack, EvidenceProfile, Provenance
from docagent_shared.ports import (
    ClockPort,
    EmbeddingPort,
    LoggerPort,
    PassageSearchPort,
    VectorStorePort,
)
from docagent_shared.report import Report, ReportStructure, SectionSpec
from docagent_shared.subject import Subject

from agents.base.contract import AgentOutcome, AgentRole, Claim, Finding

from .errors import (
    NodePortUnbound,
    PlanValidationError,
    RunBranchConflict,
    RunFanOutLimitExceeded,
    RunToolCallLimitExceeded,
)
from .state import (
    AgentStepReport,
    NodeOutcome,
    RunLimits,
    RunStatus,
    SectionVerification,
    SupervisorState,
    WrittenSection,
)

if TYPE_CHECKING:  # rag internals are only touched at the adapter boundary, never by a node
    from agents.analyzer import ExtractionPort
    from agents.base.tools import ToolBroker
    from rag.filters import CorpusPolicy

# One Editor and one Verifier invocation per section, so the branch count is the section count.
# Bounded because the fan-out is charged against the graph step cap and the run deadline: a
# template with a hundred sections would burn the whole wall-clock before rendering anything.
MAX_SECTION_BRANCHES: Final[int] = 24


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


# --------------------------------------------------------------------------- agent steps


@dataclass(frozen=True, slots=True)
class StepContext:
    """What an agent adapter needs to build its `AgentInvocation`, and nothing more.

    It carries no limit the agent may raise: `max_tool_calls` and `timeout_seconds` are the
    *remaining* run budget, and the agent's own `AgentContract.clamp()` takes the elementwise
    minimum against its ceiling, so the tighter of the two always wins.
    """

    ctx: RequestContext
    plan_id: str
    step_id: str
    attempt: int
    max_tool_calls: int
    timeout_seconds: int


@dataclass(frozen=True, slots=True)
class RetrievedEvidence:
    """The Retriever agent's answer. `pack` is never None: an abstention is an *empty* pack.

    Zero evidence is an outcome the report must state, so the absence has to be representable.
    `abstained` keeps it from being mistaken for a successful empty result.
    """

    pack: EvidencePack
    outcome: AgentOutcome
    abstained: bool = False


@dataclass(frozen=True, slots=True)
class ExtractedClaims:
    """The Analyzer agent's claims, each already carrying provenance and a support marker."""

    claims: tuple[Claim, ...]
    outcome: AgentOutcome
    extracted: int = 0
    inferred: int = 0
    missing: int = 0


@dataclass(frozen=True, slots=True)
class AuditedClaims:
    """The Auditor agent's findings. `requires_human_review` is a floor, never a ceiling."""

    findings: tuple[Finding, ...]
    outcome: AgentOutcome
    requires_human_review: bool = False
    checks_run: int = 0
    checks_skipped: int = 0


@dataclass(frozen=True, slots=True)
class SectionDraft:
    """One Editor branch: the written section plus the outcome of the invocation that wrote it."""

    written: WrittenSection
    outcome: AgentOutcome


@dataclass(frozen=True, slots=True)
class SectionVerdict:
    """One Verifier branch: the section verdict plus the outcome of the invocation."""

    verification: SectionVerification
    outcome: AgentOutcome


@runtime_checkable
class RetrieveEvidencePort(Protocol):
    """`agents.retriever.retrieve_evidence` under its contract. ACL before *and* after."""

    def __call__(
        self,
        subject: Subject,
        *,
        step: StepContext,
        top_k: int,
        section_ids: Sequence[str] = (),
        per_section: int | None = None,
    ) -> RetrievedEvidence: ...


@runtime_checkable
class ExtractClaimsPort(Protocol):
    """`agents.analyzer.analyze` under its contract. Abstains rather than claiming from the
    question: `field_keys` names what to look for, the pack is the only place it may look."""

    def __call__(
        self,
        *,
        step: StepContext,
        subject: Subject,
        pack: EvidencePack,
        field_keys: Sequence[str],
    ) -> ExtractedClaims: ...


@runtime_checkable
class AuditClaimsPort(Protocol):
    """`agents.auditor.audit` under its contract. Absence of evidence is never falsehood."""

    def __call__(
        self,
        *,
        step: StepContext,
        claims: Sequence[Claim],
        pack: EvidencePack,
        mandatory_field_keys: Sequence[str] = (),
    ) -> AuditedClaims: ...


@runtime_checkable
class WriteSectionPort(Protocol):
    """`agents.editor.edit_section` under its contract. One section, every sentence cited."""

    def __call__(
        self,
        *,
        step: StepContext,
        section: SectionSpec,
        structure_id: str,
        claims: Sequence[Claim],
        pack: EvidencePack,
    ) -> SectionDraft: ...


@runtime_checkable
class VerifySectionPort(Protocol):
    """`agents.verifier.verify` under its contract. Demotion only; it approves nothing."""

    def __call__(
        self,
        *,
        step: StepContext,
        section_id: str,
        body: str,
        claims: Sequence[Claim],
        citations: Sequence[Provenance],
        pack: EvidencePack,
    ) -> SectionVerdict: ...


@dataclass(frozen=True, slots=True)
class Ports:
    """Everything the graph is allowed to call. No node constructs a client of its own.

    The five agent ports default to None so a deployment that runs only the baseline workflow
    needs no agent adapter. A plan that *selects* an agent step without its port bound is
    refused with `NodePortUnbound` — never silently skipped.
    """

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

    retrieve_evidence: RetrieveEvidencePort | None = None
    extract_claims: ExtractClaimsPort | None = None
    audit_claims: AuditClaimsPort | None = None
    write_section: WriteSectionPort | None = None
    verify_section: VerifySectionPort | None = None
    # Narration only: (event, node name, error code). Bound per run by the consumer; the graph
    # treats a failing call as a lost frame, never as a failed node.
    progress: Callable[[str, str, str | None], None] | None = None


def default_ports(
    *,
    logger: LoggerPort,
    clock: ClockPort,
    embedder: EmbeddingPort | None = None,
    store: VectorStorePort | None = None,
    passages: PassageSearchPort | None = None,
    min_score: float,
    max_evidence_chunks: int,
    max_evidence_tokens: int,
    corpus_policy: CorpusPolicy | None = None,
    broker: ToolBroker | None = None,
    extractor: ExtractionPort | None = None,
    policy_requires_review: bool = False,
) -> Ports:
    """Bind the real implementations. Imported lazily: importing this module stays side-effect free.

    `broker` is the Tool Broker the Auditor's `rules.lookup` goes through. It is optional only
    because the three agents with an empty allowlist need none; the Auditor's adapter refuses its
    own invocation rather than reaching a ruleset without the broker.

    `extractor` is the Analyzer's `ExtractionPort` — the LLM Adapter or the rule engine. There is
    no default and no fallback: without it the `extract_claims` port stays unbound and a plan that
    selects the step is refused with `NodePortUnbound`, which is the honest outcome. Silently
    producing zero claims would read as "this document says nothing".
    """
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
            passages=passages,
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
                passages=passages,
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

    # ----------------------------------------------------------------- agent adapters
    # Each one builds the invocation, calls `run_agent` with the agent's *registered* contract,
    # and projects the result. None of them calls the agent's step function directly: doing so
    # would skip the limit clamp, the tool budget, the output validation, the provenance re-check
    # and the review floor, which is everything `run_agent` exists for.
    from docagent_shared.report import RenderedSection, SectionStatus

    from agents.analyzer import ANALYZER_CONTRACT, AnalyzerInput, analyze
    from agents.auditor import AUDITOR_CONTRACT, AuditorInput, RulesetRef, audit
    from agents.base.contract import AgentInvocation, AgentLimits
    from agents.base.runtime import refusal, run_agent
    from agents.editor import EDITOR_CONTRACT, EditorInput, EditorStatus, edit_section
    from agents.retriever import RETRIEVER_CONTRACT, RetrieverInput, retrieve_evidence
    from agents.verifier import VERIFIER_CONTRACT, VerifierInput, apply_verdicts, verify
    from export.report import NO_EVIDENCE_BODY_KEY

    # The baseline ruleset the Auditor resolves through its one read-only tool.
    AUDIT_RULESET = RulesetRef(ruleset_id="baseline", version="1.0.0")

    def _invocation(step: StepContext) -> AgentInvocation:
        """Imposed limits, read-only to the agent. `clamp()` can only lower them further."""
        return AgentInvocation(
            identity=step.ctx,
            plan_id=step.plan_id,
            step_id=step.step_id,
            attempt=step.attempt,
            limits=AgentLimits(
                # Deliberately generous: every one of these is an elementwise `min` against the
                # contract ceiling, so the contract is what actually decides.
                max_output_tokens=1_000_000,
                timeout_seconds=step.timeout_seconds,
                max_tool_calls=step.max_tool_calls,
            ),
        )

    def _retrieve_evidence(
        subject: Subject,
        *,
        step: StepContext,
        top_k: int,
        section_ids: Sequence[str] = (),
        per_section: int | None = None,
    ) -> RetrievedEvidence:
        payload = RetrieverInput(
            invocation=_invocation(step),
            subject=subject,
            corpus_policy=corpus_policy,
            top_k=top_k,
            min_score=min_score,
            max_chunks=max_evidence_chunks,
            max_tokens=max_evidence_tokens,
            section_ids=tuple(section_ids),
            per_section=per_section,
        )
        run = run_agent(
            RETRIEVER_CONTRACT,
            lambda ctx: retrieve_evidence(
                ctx,
                embedder=embedder,
                store=store,
                passages=passages,
                clock=clock,
                logger=logger,
            ),
            payload,
            invocation=payload.invocation,
            logger=logger,
            policy_requires_review=policy_requires_review,
        )
        output = run.output
        if output is None or output.pack is None:
            # The agent abstained or failed. An empty pack, built with allow_empty, is what lets
            # the report *state* that nothing was found instead of inventing an answer.
            empty = build_evidence_pack(
                subject,
                (),
                corpus_id=step.ctx.corpus_id,
                clock=clock,
                truncated=False,
                allow_empty=True,
            )
            return RetrievedEvidence(pack=empty, outcome=run.outcome, abstained=True)
        return RetrievedEvidence(pack=output.pack, outcome=run.outcome)

    def _extract_claims(
        *,
        step: StepContext,
        subject: Subject,
        pack: EvidencePack,
        field_keys: Sequence[str],
    ) -> ExtractedClaims:
        if extractor is None:  # unreachable: the port is only bound when an extractor exists
            raise NodePortUnbound("node_port_unbound", step="extract_claims")
        payload = AnalyzerInput(
            invocation=_invocation(step),
            field_keys=tuple(field_keys),
            evidence_pack=pack,
            subject=subject,
            allow_inference=False,
        )
        run = run_agent(
            ANALYZER_CONTRACT,
            lambda ctx: analyze(ctx, extractor=extractor),
            payload,
            invocation=payload.invocation,
            logger=logger,
            policy_requires_review=policy_requires_review,
        )
        output = run.output
        if output is None:
            return ExtractedClaims(claims=(), outcome=run.outcome)
        return ExtractedClaims(
            claims=output.claims,
            outcome=run.outcome,
            extracted=output.coverage.extracted,
            inferred=output.coverage.inferred,
            missing=output.coverage.missing,
        )

    def _audit_claims(
        *,
        step: StepContext,
        claims: Sequence[Claim],
        pack: EvidencePack,
        mandatory_field_keys: Sequence[str] = (),
    ) -> AuditedClaims:
        if broker is None:
            # Fail closed, and say so as a refusal with review raised rather than an exception:
            # the Auditor's one tool resolves the ruleset, and a ruleset it could not resolve is
            # an audit that did not happen.
            return AuditedClaims(
                findings=(),
                outcome=refusal(reason_key="auditor.tool_broker_unavailable", needs_review=True),
                requires_human_review=True,
            )
        payload = AuditorInput(
            invocation=_invocation(step),
            claims=tuple(claims),
            ruleset=AUDIT_RULESET,
            evidence_pack=pack,
            mandatory_field_keys=tuple(mandatory_field_keys),
        )
        run = run_agent(
            AUDITOR_CONTRACT,
            lambda ctx: audit(ctx, clock=clock),
            payload,
            invocation=payload.invocation,
            logger=logger,
            broker=broker,
            policy_requires_review=policy_requires_review,
        )
        output = run.output
        if output is None:
            return AuditedClaims(findings=(), outcome=run.outcome, requires_human_review=True)
        return AuditedClaims(
            findings=output.findings,
            outcome=run.outcome,
            requires_human_review=output.requires_human_review,
            checks_run=output.summary.checks_run,
            checks_skipped=output.summary.checks_skipped,
        )

    def _unsupported_section(spec: SectionSpec, reason_key: str) -> WrittenSection:
        """Every planned section is emitted. An absent section reads as 'nothing to say'."""
        return WrittenSection(
            section=RenderedSection(
                spec=spec,
                # An i18n key, never prose: the UI decides how to say "no evidence".
                body=NO_EVIDENCE_BODY_KEY,
                citations=(),
                status=SectionStatus.UNSUPPORTED,
            ),
            needs_review=True,
            reason_key=reason_key,
        )

    def _write_section(
        *,
        step: StepContext,
        section: SectionSpec,
        structure_id: str,
        claims: Sequence[Claim],
        pack: EvidencePack,
    ) -> SectionDraft:
        if not claims:
            # The Editor's contract refuses an invocation with no claim, and rightly: a section
            # written from nothing is prose without provenance. Reported as unsupported.
            return SectionDraft(
                written=_unsupported_section(section, "editor.no_claims_for_section"),
                outcome=refusal(reason_key="editor.no_claims_for_section", needs_review=True),
            )
        payload = EditorInput(
            invocation=_invocation(step),
            section=section,
            structure_id=structure_id,
            claims=tuple(claims),
            evidence_pack=pack,
        )
        run = run_agent(
            EDITOR_CONTRACT,
            edit_section,
            payload,
            invocation=payload.invocation,
            logger=logger,
            policy_requires_review=policy_requires_review,
        )
        output = run.output
        if output is None or output.status is EditorStatus.UNSUPPORTED or not output.body:
            return SectionDraft(
                written=_unsupported_section(
                    section, run.outcome.reason_key or "editor.section_unsupported"
                ),
                outcome=run.outcome,
            )
        status = (
            SectionStatus.SUPPORTED
            if output.status is EditorStatus.SUPPORTED
            else SectionStatus.PARTIAL
        )
        return SectionDraft(
            written=WrittenSection(
                section=RenderedSection(
                    spec=section,
                    body=output.body,
                    citations=output.citations,
                    status=status,
                ),
                needs_review=run.outcome.needs_review,
                reason_key=run.outcome.reason_key,
                inferred_claim_count=len(output.inferred_claim_ids),
                claim_ids=output.claim_ids,
            ),
            outcome=run.outcome,
        )

    def _verify_section(
        *,
        step: StepContext,
        section_id: str,
        body: str,
        claims: Sequence[Claim],
        citations: Sequence[Provenance],
        pack: EvidencePack,
    ) -> SectionVerdict:
        payload = VerifierInput(
            invocation=_invocation(step),
            section_id=section_id,
            body=body,
            claims=tuple(claims),
            citations=tuple(citations),
            evidence_pack=pack,
        )
        run = run_agent(
            VERIFIER_CONTRACT,
            verify,
            payload,
            invocation=payload.invocation,
            logger=logger,
            policy_requires_review=policy_requires_review,
        )
        output = run.output
        if output is None:
            # A verification that did not complete is not a pass. Unsupported, review raised.
            return SectionVerdict(
                verification=SectionVerification(
                    section_id=section_id, status="unsupported", requires_human_review=True
                ),
                outcome=run.outcome,
            )
        return SectionVerdict(
            verification=SectionVerification(
                section_id=output.section_id,
                status=output.section_status.value,
                requires_human_review=output.requires_human_review,
                supported=output.counts.supported,
                partial=output.counts.partial,
                unsupported=output.counts.unsupported,
                contradicted=output.counts.contradicted,
                uncited_sentences=output.counts.uncited_sentences,
                # `apply_verdicts` goes through `Claim.demoted_to`, so it can only ever demote.
                claims=apply_verdicts(tuple(claims), output.verdicts),
            ),
            outcome=run.outcome,
        )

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
        retrieve_evidence=_retrieve_evidence,
        # Left unbound without an extractor: a plan that selects the step is then refused, which
        # is the honest outcome. See the docstring.
        extract_claims=None if extractor is None else _extract_claims,
        audit_claims=_audit_claims,
        write_section=_write_section,
        verify_section=_verify_section,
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


def _require_port[T](port: T | None, step: str) -> T:
    """A planned step with no adapter stops the run. Skipping it would fake a completed run."""
    if port is None:
        raise NodePortUnbound("node_port_unbound", step=step)
    return port


def _step_context(state: SupervisorState, step_id: str, *, attempt: int = 1) -> StepContext:
    """Scope one agent invocation. The remaining run budget, never a fresh one."""
    limits: RunLimits = state.limits
    return StepContext(
        ctx=state.ctx,
        plan_id=state.plan.plan_id,
        step_id=step_id,
        attempt=attempt,
        max_tool_calls=max(0, limits.max_tool_calls - state.tool_calls_used),
        # At least one second: a run already past its deadline is stopped by the graph's own
        # bound check, not by handing an agent a zero timeout it would read as "no budget".
        timeout_seconds=max(1, int(limits.run_timeout_s)),
    )


def _step_report(step: str, role: AgentRole, outcome: AgentOutcome) -> AgentStepReport:
    """Project an agent outcome into the loggable record. Counters and keys only."""
    usage = outcome.usage
    return AgentStepReport(
        step=step,
        role=role.value,
        status=outcome.status.value,
        reason_key=outcome.reason_key,
        error_code=outcome.error_code,
        needs_review=outcome.needs_review,
        duration_ms=usage.duration_ms,
        tool_calls=usage.tool_calls or 0,
        retries=usage.retries or 0,
    )


def _agent_log(
    state: SupervisorState, report: AgentStepReport, **extra: object
) -> dict[str, object]:
    """One log line per agent step: the run scope, then the step's own counters, namespaced.

    Namespaced on purpose. `AgentStepReport`, `WrittenSection`, `SectionVerification` and
    `SupervisorState` all define `status` or `claim_count`, so merging them raw is a collision —
    silently the wrong value, or a TypeError. Prefixing keeps both readable in one line.
    """
    return {
        **state.log_fields(),
        **{f"agent_{key}": value for key, value in report.log_fields().items()},
        **{f"agent_{key}": value for key, value in extra.items()},
    }


def _field_keys_for(structure: ReportStructure) -> tuple[str, ...]:
    """What the Analyzer is asked to look for: one key per distinct section kind.

    Derived from the selected structure, which was itself chosen from the subject and the numeric
    evidence profile. Nothing here comes from a passage, so document content cannot widen the
    extraction request.
    """
    seen: dict[str, None] = {}
    for spec in structure.sections:
        seen.setdefault(f"section.{spec.kind.value}", None)
    return tuple(seen)


def _claims_for_section(claims: Sequence[Claim], spec: SectionSpec) -> tuple[Claim, ...]:
    """The claims allocated to one section, by the field key its kind declares."""
    key = f"section.{spec.kind.value}"
    return tuple(claim for claim in claims if claim.field_key == key)


def _assert_branch_count(count: int, *, step: str) -> None:
    if count > MAX_SECTION_BRANCHES:
        raise RunFanOutLimitExceeded(
            "run_fanout_limit_exceeded",
            step=step,
            branches=count,
            max_branches=MAX_SECTION_BRANCHES,
        )


def retrieve_evidence_node(state: SupervisorState, ports: Ports) -> NodeResult:
    """Retrieval through the Retriever agent's contract.

    One tool-call charge, exactly as the bare `retrieve` node: the budget counts searches, not
    which adapter performed them. An abstention raises the review floor instead of ending the
    run, because "no evidence found" is a result a person must see, not a crash.
    """
    subject = _require(state.subject, "retrieve_without_subject")
    assert_query_resolved(subject.text)
    port = _require_port(ports.retrieve_evidence, "retrieve_evidence")
    _spend_tool_calls(state, 1)

    result = port(
        subject,
        step=_step_context(state, "retrieve-evidence"),
        top_k=state.request.top_k,
    )
    report = _step_report("retrieve_evidence", AgentRole.RETRIEVER, result.outcome)
    ports.logger.info("graph.agent_step", **_agent_log(state, report, abstained=result.abstained))
    return NodeResult(
        state.with_review_floor(
            result.outcome.needs_review or result.abstained,
            evidence=result.pack,
            tool_calls_used=state.tool_calls_used + 1,
            agent_steps=(*state.agent_steps, report),
        ),
        NodeOutcome.OK,
    )


def extract_claims_node(state: SupervisorState, ports: Ports) -> NodeResult:
    """The Analyzer turns the assigned pack into atomic claims, each with its provenance.

    Runs after `select_structure` on purpose: the structure is what says which field keys are
    worth extracting, so the request is bounded by the report that will be written.
    """
    subject = _require(state.subject, "extract_without_subject")
    pack = _require(state.evidence, "extract_without_evidence")
    structure = _require(state.structure, "extract_without_structure")
    port = _require_port(ports.extract_claims, "extract_claims")

    result = port(
        step=_step_context(state, "extract-claims"),
        subject=subject,
        pack=pack,
        field_keys=_field_keys_for(structure),
    )
    report = _step_report("extract_claims", AgentRole.ANALYZER, result.outcome)
    ports.logger.info(
        "graph.agent_step",
        **_agent_log(
            state,
            report,
            extracted=result.extracted,
            inferred=result.inferred,
            missing=result.missing,
        ),
    )
    return NodeResult(
        state.with_review_floor(
            result.outcome.needs_review,
            claims=result.claims,
            agent_steps=(*state.agent_steps, report),
        ),
        NodeOutcome.OK,
    )


def audit_claims_node(state: SupervisorState, ports: Ports) -> NodeResult:
    """The Auditor types every problem it finds and never turns a gap into a falsehood.

    A finding that demands review raises the floor. There is no branch here that lowers it, and
    the gate reads the floor, so an audited run cannot auto-approve.
    """
    pack = _require(state.evidence, "audit_without_evidence")
    port = _require_port(ports.audit_claims, "audit_claims")
    if not state.claims:
        # Nothing was extracted, so there is nothing to audit. Recorded as a skipped check, and
        # it raises review: an audit that could not run is not an audit that passed.
        skipped = AgentStepReport(
            step="audit_claims",
            role=AgentRole.AUDITOR.value,
            status="refused",
            reason_key="auditor.no_claims_to_check",
        )
        ports.logger.warn("graph.agent_step", **_agent_log(state, skipped))
        return NodeResult(
            state.with_review_floor(True, agent_steps=(*state.agent_steps, skipped)),
            NodeOutcome.OK,
        )

    result = port(step=_step_context(state, "audit-claims"), claims=state.claims, pack=pack)
    report = _step_report("audit_claims", AgentRole.AUDITOR, result.outcome)
    ports.logger.info(
        "graph.agent_step",
        **_agent_log(
            state, report, checks_run=result.checks_run, checks_skipped=result.checks_skipped
        ),
    )
    return NodeResult(
        state.with_review_floor(
            result.outcome.needs_review or result.requires_human_review,
            findings=result.findings,
            # The Auditor holds a tool allowlist, and `_step_context` handed it the remaining run
            # budget: what it spent is charged back, or the next step would get that budget again.
            tool_calls_used=state.tool_calls_used + report.tool_calls,
            agent_steps=(*state.agent_steps, report),
        ),
        NodeOutcome.OK,
    )


def write_sections_node(state: SupervisorState, ports: Ports) -> NodeResult:
    """Bounded fan-out: one Editor branch per planned section, then a fan-in that merges them.

    The branches are independent by construction — each sees only the claims allocated to its own
    section and only the evidence assigned to it — so the merge is an ordered concatenation plus
    the conflict check below. Execution is serial: see the orchestrator README on why logical
    parallelism is not thread parallelism on a 4-vCPU host.
    """
    structure = _require(state.structure, "write_without_structure")
    pack = _require(state.evidence, "write_without_evidence")
    port = _require_port(ports.write_section, "write_sections")
    _assert_branch_count(len(structure.sections), step="write_sections")

    drafts: list[SectionDraft] = []
    reports: list[AgentStepReport] = []
    raised = False
    for index, spec in enumerate(structure.sections):
        draft = port(
            step=_step_context(state, f"write-section-{index}"),
            section=spec,
            structure_id=structure.structure_id,
            claims=_claims_for_section(state.claims, spec),
            pack=pack,
        )
        report = _step_report(f"write_sections[{index}]", AgentRole.EDITOR, draft.outcome)
        reports.append(report)
        drafts.append(draft)
        raised = raised or draft.outcome.needs_review or draft.written.needs_review
        ports.logger.info(
            "graph.agent_step", **_agent_log(state, report, **draft.written.log_fields())
        )

    written = _merge_sections(structure, drafts)
    return NodeResult(
        state.with_review_floor(
            raised,
            written_sections=written,
            agent_steps=(*state.agent_steps, *reports),
        ),
        NodeOutcome.OK,
    )


def _merge_sections(
    structure: ReportStructure, drafts: Sequence[SectionDraft]
) -> tuple[WrittenSection, ...]:
    """Fan-in. Typed merge in structure order, with the two conflicts worth detecting.

    A branch that answered for a section nobody planned, or two branches answering for the same
    one, is a merge conflict and never resolved by preferring one of them: a report assembled by
    picking a winner is a report nobody can audit.
    """
    planned = structure.section_ids
    by_id: dict[str, WrittenSection] = {}
    for draft in drafts:
        section_id = draft.written.section_id
        if section_id not in planned:
            raise RunBranchConflict(
                "run_branch_conflict", reason="section_not_in_structure", section_id=section_id
            )
        if section_id in by_id:
            raise RunBranchConflict(
                "run_branch_conflict", reason="duplicate_section_branch", section_id=section_id
            )
        by_id[section_id] = draft.written
    missing = [section_id for section_id in planned if section_id not in by_id]
    if missing:
        # Every planned section is emitted, even unsupported. A silently absent section reads as
        # "nothing to say" when the truth is "nobody looked".
        raise RunBranchConflict(
            "run_branch_conflict", reason="section_branch_missing", missing_count=len(missing)
        )
    return tuple(by_id[section_id] for section_id in planned)


def verify_sections_node(state: SupervisorState, ports: Ports) -> NodeResult:
    """Bounded fan-out: one Verifier branch per written section. Demotion only.

    The verdicts are applied back onto the claims through `Claim.demoted_to`, so a second pass can
    only ever lower a verification, never restore one. A contradiction or an uncited sentence
    raises the review floor.
    """
    pack = _require(state.evidence, "verify_without_evidence")
    port = _require_port(ports.verify_section, "verify_sections")
    if not state.written_sections:
        raise PlanValidationError("verify_without_written_sections")
    _assert_branch_count(len(state.written_sections), step="verify_sections")

    verifications: list[SectionVerification] = []
    reports: list[AgentStepReport] = []
    demoted: dict[str, Claim] = {}
    raised = False
    for index, written in enumerate(state.written_sections):
        section = written.section
        claims = tuple(claim for claim in state.claims if claim.claim_id in set(written.claim_ids))
        if not claims:
            # No claim was written into this section, so there is nothing to verify against.
            # Recorded, and it raises review: an unverifiable section is not a verified one.
            skipped = AgentStepReport(
                step=f"verify_sections[{index}]",
                role=AgentRole.VERIFIER.value,
                status="refused",
                reason_key="verifier.no_claims_to_check",
            )
            reports.append(skipped)
            verifications.append(
                SectionVerification(
                    section_id=section.spec.section_id,
                    status="unsupported",
                    requires_human_review=True,
                )
            )
            raised = True
            ports.logger.warn("graph.agent_step", **_agent_log(state, skipped))
            continue

        verdict = port(
            step=_step_context(state, f"verify-section-{index}"),
            section_id=section.spec.section_id,
            body=section.body,
            claims=claims,
            citations=section.citations,
            pack=pack,
        )
        report = _step_report(f"verify_sections[{index}]", AgentRole.VERIFIER, verdict.outcome)
        reports.append(report)
        verifications.append(verdict.verification)
        raised = (
            raised or verdict.outcome.needs_review or (verdict.verification.requires_human_review)
        )
        for claim in verdict.verification.claims:
            demoted[claim.claim_id] = claim
        ports.logger.info(
            "graph.agent_step",
            **_agent_log(state, report, **verdict.verification.log_fields()),
        )

    # Demotion only: `demoted_to` picks the weaker of the two verifications, so re-applying a
    # verdict can never promote a claim back up.
    merged = tuple(
        demoted[claim.claim_id].demoted_to(claim.verification)
        if claim.claim_id in demoted
        else claim
        for claim in state.claims
    )
    return NodeResult(
        state.with_review_floor(
            raised,
            claims=merged,
            verifications=tuple(verifications),
            agent_steps=(*state.agent_steps, *reports),
        ),
        NodeOutcome.OK,
    )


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
    """Assemble the report.

    On a workflow where the Editor wrote the sections, rendering is assembly, not generation: the
    written sections are used as they are. Re-rendering them from the pack would silently discard
    the Editor's cited prose and the Verifier's verdicts on it.
    """
    structure = _require(state.structure, "render_without_structure")
    pack = _require(state.evidence, "render_without_evidence")
    if state.written_sections:
        report = Report(
            structure=structure,
            sections=tuple(written.section for written in state.written_sections),
            generated_at=ports.clock.now(),
            run_id=state.ctx.run_id,
        )
    else:
        report = ports.render_report(structure, pack=pack, ctx=state.ctx)
    return NodeResult(state.advance(report=report), NodeOutcome.OK)


def review_gate_node(state: SupervisorState, ports: Ports) -> NodeResult:
    """Terminal node. It halts for a person; it never approves on anyone's behalf.

    The requirement is the floor over the policy snapshot, the plan AND the agent outcomes
    (`SupervisorState.review_required`), so neither a tampered plan nor a quiet agent can
    auto-approve: the gate is part of the graph, not a plan step the Decision Maker can drop.
    """
    _require(state.report, "review_without_report")
    reason_key = (
        state.plan.review_reason_key
        or _agent_review_reason(state)
        or "review.reason.policy_imposed"
    )

    if state.review_required:
        halted = state.advance(status=RunStatus.AWAITING_REVIEW, review_reason_key=reason_key)
        ports.logger.info("graph.review_required", **halted.log_fields())
        return NodeResult(halted, NodeOutcome.HALT_FOR_REVIEW)

    return NodeResult(state.advance(status=RunStatus.COMPLETED), NodeOutcome.OK)


def _agent_review_reason(state: SupervisorState) -> str | None:
    """The first agent reason key that raised review, so the halt says which step asked for it."""
    for report in state.agent_steps:
        if report.needs_review and report.reason_key:
            return report.reason_key
    if state.agent_review_required:
        return "review.reason.agent_raised"
    return None


Node = Callable[[SupervisorState, Ports], NodeResult]

REFINE_SECTION_EVIDENCE = "refine_section_evidence"
PLAN_SECTION_EVIDENCE = "plan_section_evidence"
REVIEW_GATE = "review_gate"

# The structural nodes are appended by the graph, never selected by a plan: query resolution and
# evidence assignment are invariants of rendering, and the review gate is policy enforcement.
NODE_REGISTRY: Mapping[str, Node] = {
    "analyse_subject": analyse_subject_node,
    "retrieve": retrieve_node,
    "retrieve_evidence": retrieve_evidence_node,
    "profile_evidence": profile_evidence_node,
    "select_structure": select_structure_node,
    "extract_claims": extract_claims_node,
    "audit_claims": audit_claims_node,
    "write_sections": write_sections_node,
    "verify_sections": verify_sections_node,
    REFINE_SECTION_EVIDENCE: refine_section_evidence_node,
    PLAN_SECTION_EVIDENCE: plan_section_evidence_node,
    "render_report": render_report_node,
    REVIEW_GATE: review_gate_node,
}

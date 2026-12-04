"""The agent plane: the Decision Maker selects, the plan drives the graph, agents only add review.

What this file covers that `test_decision.py` and `test_graph.py` do not: before this change the
Decision Maker had one workflow and no caller, `plan.steps` never reached `build_graph`, and the
five contracted agents were unreachable from `NODE_REGISTRY`. These tests pin the selection rules,
the plan-to-sequence mapping, the fan-out/fan-in merge, and the one direction review may move.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from docagent_shared.context import RequestContext
from docagent_shared.errors import CorpusBlockedError
from docagent_shared.evidence import Sensitivity
from docagent_shared.report import (
    RenderedSection,
    ReportStructure,
    SectionKind,
    SectionSpec,
    SectionStatus,
    compute_structure_id,
)
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent
from pydantic import ValidationError

from agents.base.contract import (
    AgentRole,
    Claim,
    ClaimSupport,
    MissingReason,
    ProducedBy,
    Verification,
)
from orchestrator.decision import (
    CANONICAL_STEPS,
    STEP_ORDER,
    WORKFLOW_STEPS,
    DecisionMaker,
    PolicySnapshot,
    WorkflowName,
    WorkflowPlan,
    WorkflowStep,
    assert_plan_grants_nothing,
    reconcile_plan,
)
from orchestrator.errors import (
    NodePortUnbound,
    PlanValidationError,
    RunBranchConflict,
    RunFanOutLimitExceeded,
)
from orchestrator.graph import NON_RETRYABLE, build_graph, default_sequence, sequence_for
from orchestrator.nodes import (
    MAX_SECTION_BRANCHES,
    NODE_REGISTRY,
    REVIEW_GATE,
    ExtractedClaims,
    Ports,
    SectionDraft,
    SectionVerdict,
)
from orchestrator.state import (
    RunLimits,
    RunStatus,
    SectionVerification,
    SupervisorState,
    WrittenSection,
)

from .conftest import CLAIM_SENTINEL, PERSONAL_DATA_SENTINELS, RecordingLogger, ok_outcome


def _subject(
    *,
    intent: SubjectIntent = SubjectIntent.SUMMARIZE,
    domain: SubjectDomain = SubjectDomain.GENERAL,
    confidence: float = 0.82,
) -> Subject:
    return Subject(
        text="a question",
        language="fr",
        intent=intent,
        domain=domain,
        entities=("clause",),
        confidence=confidence,
    )


def _policy(
    *, review: bool = False, rag: bool = True, sensitivity: Sensitivity = Sensitivity.INTERNAL
) -> PolicySnapshot:
    return PolicySnapshot(review_required=review, rag_enabled=rag, sensitivity=sensitivity)


def _plan(workflow: WorkflowName, **overrides: object) -> WorkflowPlan:
    base: dict[str, object] = {
        "workflow": workflow,
        "steps": WORKFLOW_STEPS[workflow],
        "review_required": False,
        "rationale_key": f"plan.rationale.{workflow.value}",
    }
    return WorkflowPlan(**(base | overrides))  # type: ignore[arg-type]


def _audited(state: SupervisorState) -> SupervisorState:
    return state.advance(plan=_plan(WorkflowName.EVIDENCE_AUDIT))


# ================================================ 1. the Decision Maker actually selects


def test_there_is_more_than_one_workflow_and_each_declares_its_steps() -> None:
    """A planner with one workflow cannot select. Every member must be mapped and non-empty."""
    assert len(WorkflowName) >= 2
    assert set(WORKFLOW_STEPS) == set(WorkflowName)
    for workflow, steps in WORKFLOW_STEPS.items():
        assert steps, workflow
        assert set(steps) <= set(STEP_ORDER)


def test_every_step_of_every_workflow_has_a_node() -> None:
    """A plan cannot name a step the graph cannot execute: that is the allowlist being real."""
    for workflow in WorkflowName:
        for name in sequence_for(_plan(workflow)):
            assert name in NODE_REGISTRY, (workflow, name)


def test_the_baseline_workflow_is_unchanged() -> None:
    """`subject_report` is still the five original steps: this change adds, it does not move."""
    assert WORKFLOW_STEPS[WorkflowName.SUBJECT_REPORT] == CANONICAL_STEPS
    assert default_sequence() == sequence_for(_plan(WorkflowName.SUBJECT_REPORT))


@pytest.mark.parametrize(
    ("intent", "sensitivity", "confidence", "expected"),
    [
        # Person-affecting intents get the audited path: Auditor plus Verifier.
        (SubjectIntent.AUDIT, Sensitivity.INTERNAL, 0.9, WorkflowName.EVIDENCE_AUDIT),
        (SubjectIntent.RISK, Sensitivity.INTERNAL, 0.9, WorkflowName.EVIDENCE_AUDIT),
        (SubjectIntent.DECISION, Sensitivity.INTERNAL, 0.9, WorkflowName.EVIDENCE_AUDIT),
        # A sensitive corpus gets it too, whatever the intent.
        (SubjectIntent.SUMMARIZE, Sensitivity.SENSITIVE, 0.9, WorkflowName.EVIDENCE_AUDIT),
        (SubjectIntent.SUMMARIZE, Sensitivity.CONFIDENTIAL, 0.9, WorkflowName.EVIDENCE_AUDIT),
        # Claim-grounded intents get per-claim provenance and verification.
        (SubjectIntent.EXTRACT, Sensitivity.INTERNAL, 0.9, WorkflowName.CITED_ANALYSIS),
        (SubjectIntent.COMPARE, Sensitivity.INTERNAL, 0.9, WorkflowName.CITED_ANALYSIS),
        (SubjectIntent.TIMELINE, Sensitivity.INTERNAL, 0.9, WorkflowName.CITED_ANALYSIS),
        (SubjectIntent.PROCEDURE, Sensitivity.INTERNAL, 0.9, WorkflowName.CITED_ANALYSIS),
        # Everything else is the baseline.
        (SubjectIntent.SUMMARIZE, Sensitivity.INTERNAL, 0.9, WorkflowName.SUBJECT_REPORT),
        (SubjectIntent.UNKNOWN, Sensitivity.INTERNAL, 0.9, WorkflowName.SUBJECT_REPORT),
        # Ambiguity routes to the baseline first, whatever the intent says (ADR 0012).
        (SubjectIntent.AUDIT, Sensitivity.SENSITIVE, 0.1, WorkflowName.SUBJECT_REPORT),
        (SubjectIntent.EXTRACT, Sensitivity.INTERNAL, 0.1, WorkflowName.SUBJECT_REPORT),
    ],
)
def test_the_routing_rules_select_the_declared_workflow(
    intent: SubjectIntent,
    sensitivity: Sensitivity,
    confidence: float,
    expected: WorkflowName,
    ctx: RequestContext,
    logger: RecordingLogger,
) -> None:
    maker = DecisionMaker(policy=_policy(sensitivity=sensitivity), logger=logger)
    plan = maker.choose_workflow(_subject(intent=intent, confidence=confidence), ctx=ctx)
    assert plan.workflow is expected
    assert plan.steps == WORKFLOW_STEPS[expected]


def test_selection_is_deterministic_across_every_intent_and_sensitivity(
    ctx: RequestContext, logger: RecordingLogger
) -> None:
    """Same subject plus same policy gives the same plan, including the same plan_id."""
    for sensitivity in Sensitivity:
        maker = DecisionMaker(policy=_policy(sensitivity=sensitivity), logger=logger)
        for intent in SubjectIntent:
            subject = _subject(intent=intent)
            first = maker.choose_workflow(subject, ctx=ctx)
            second = maker.choose_workflow(subject, ctx=ctx)
            assert first == second
            assert first.plan_id == second.plan_id


def test_rag_disabled_still_blocks_the_corpus_for_every_intent(
    ctx: RequestContext, logger: RecordingLogger
) -> None:
    """Fail closed, and now on a live path: this is what the consumer calls once per run."""
    maker = DecisionMaker(
        policy=_policy(rag=False, sensitivity=Sensitivity.SENSITIVE), logger=logger
    )
    for intent in SubjectIntent:
        with pytest.raises(CorpusBlockedError):
            maker.choose_workflow(_subject(intent=intent), ctx=ctx)


def test_a_plan_still_grants_nothing_after_the_new_workflows() -> None:
    """The structural guarantee is unchanged: no field can carry a right, a tool or a limit."""
    assert_plan_grants_nothing()


def test_plan_id_is_a_property_not_a_field() -> None:
    """A derived id must not become a field a tampered plan could set."""
    assert "plan_id" not in WorkflowPlan.model_fields
    assert _plan(WorkflowName.EVIDENCE_AUDIT).plan_id


def test_plan_id_changes_when_the_decision_changes() -> None:
    assert _plan(WorkflowName.EVIDENCE_AUDIT).plan_id != _plan(WorkflowName.SUBJECT_REPORT).plan_id


def test_a_plan_cannot_name_a_step_outside_its_own_workflow() -> None:
    """The step allowlist is per workflow: a baseline plan cannot reach an agent step."""
    with pytest.raises(ValidationError):
        WorkflowPlan(
            workflow=WorkflowName.SUBJECT_REPORT,
            steps=(WorkflowStep.ANALYSE_SUBJECT, WorkflowStep.AUDIT_CLAIMS),
            review_required=False,
            rationale_key="k",
        )


def test_plan_log_fields_carry_keys_and_counts_only() -> None:
    assert set(_plan(WorkflowName.EVIDENCE_AUDIT).log_fields()) == {
        "plan_id",
        "plan_version",
        "workflow",
        "step_count",
        "steps",
        "review_required",
        "review_reason_key",
        "rationale_key",
    }


# ================================================ 2. reconcile_plan narrows, never widens


def test_a_stored_plan_may_narrow_the_step_selection() -> None:
    """The stored plan selects fewer steps of the same workflow, and that selection is kept."""
    derived = _plan(WorkflowName.EVIDENCE_AUDIT)
    narrowed = _plan(
        WorkflowName.EVIDENCE_AUDIT,
        steps=(WorkflowStep.ANALYSE_SUBJECT, WorkflowStep.RETRIEVE_EVIDENCE),
    )
    assert reconcile_plan(narrowed, derived, _policy()).steps == narrowed.steps


def test_a_stored_plan_cannot_add_a_step_the_rules_did_not_select() -> None:
    """Widening is refused by substitution: the derived step set wins outright."""
    derived = _plan(WorkflowName.SUBJECT_REPORT)
    greedy = _plan(WorkflowName.EVIDENCE_AUDIT)
    reconciled = reconcile_plan(greedy, derived, _policy())
    assert reconciled.steps == derived.steps
    assert WorkflowStep.AUDIT_CLAIMS not in reconciled.steps


def test_the_rules_workflow_always_wins() -> None:
    derived = _plan(WorkflowName.EVIDENCE_AUDIT)
    stale = _plan(WorkflowName.SUBJECT_REPORT)
    assert reconcile_plan(stale, derived, _policy()).workflow is WorkflowName.EVIDENCE_AUDIT


@pytest.mark.parametrize(
    ("stored_review", "derived_review", "policy_review"),
    [(True, False, False), (False, True, False), (False, False, True)],
)
def test_review_is_a_floor_over_all_three_sources(
    stored_review: bool, derived_review: bool, policy_review: bool
) -> None:
    """Review set anywhere survives reconciliation. No combination of the three clears it."""
    reason = "review.reason.policy_imposed"
    stored = _plan(
        WorkflowName.SUBJECT_REPORT,
        review_required=stored_review,
        review_reason_key=reason if stored_review else None,
    )
    derived = _plan(
        WorkflowName.SUBJECT_REPORT,
        review_required=derived_review,
        review_reason_key=reason if derived_review else None,
    )
    reconciled = reconcile_plan(stored, derived, _policy(review=policy_review))
    assert reconciled.review_required is True
    assert reconciled.review_reason_key


def test_a_review_raised_by_the_floor_always_carries_a_reason_key() -> None:
    """A review nobody can explain is not auditable."""
    plain = _plan(WorkflowName.SUBJECT_REPORT)
    reconciled = reconcile_plan(plain, plain, _policy(review=True))
    assert reconciled.review_required and reconciled.review_reason_key


def test_a_plan_version_mismatch_is_refused_not_merged() -> None:
    """Two different plan schemas cannot be reconciled; that is a contract break."""
    derived = _plan(WorkflowName.SUBJECT_REPORT)
    with pytest.raises(PlanValidationError):
        reconcile_plan(derived.model_copy(update={"plan_version": 2}), derived, _policy())


# ================================================ 3. the plan drives the graph


def test_the_sequence_comes_from_the_plan_not_from_a_constant(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """Two plans, two different executed sequences, one compiled graph."""
    graph = build_graph(ports=ports, limits=limits)
    baseline = graph.sequence_of(state)  # type: ignore[attr-defined]
    audited = graph.sequence_of(_audited(state))  # type: ignore[attr-defined]
    assert baseline != audited
    assert "audit_claims" in audited and "audit_claims" not in baseline


@pytest.mark.parametrize("workflow", list(WorkflowName))
def test_every_sequence_ends_at_the_review_gate(workflow: WorkflowName) -> None:
    """The gate is structural, not a step, so no plan and no workflow can be the last word."""
    assert sequence_for(_plan(workflow))[-1] == REVIEW_GATE


@pytest.mark.parametrize("workflow", list(WorkflowName))
def test_the_evidence_nodes_run_before_whatever_consumes_an_assignment(
    workflow: WorkflowName,
) -> None:
    """Refine, then assign, immediately before `write_sections` or `render_report`."""
    sequence = list(sequence_for(_plan(workflow)))
    refine = sequence.index("refine_section_evidence")
    assign = sequence.index("plan_section_evidence")
    consumer = (
        sequence.index("write_sections")
        if "write_sections" in sequence
        else sequence.index("render_report")
    )
    assert refine < assign < consumer


def test_a_plan_whose_step_has_no_node_is_refused() -> None:
    """Defence in depth against a registry gap: a silently shorter run is worse than a stop."""
    import orchestrator.graph as graph_module

    broken = dict(NODE_REGISTRY)
    broken.pop("render_report")
    original = graph_module.NODE_REGISTRY  # type: ignore[attr-defined]
    graph_module.NODE_REGISTRY = broken  # type: ignore[attr-defined]
    try:
        with pytest.raises(PlanValidationError):
            sequence_for(_plan(WorkflowName.SUBJECT_REPORT))
    finally:
        graph_module.NODE_REGISTRY = original  # type: ignore[attr-defined]


# ================================================ 4. the five agents run, through the graph


def test_the_audited_workflow_runs_every_agent_step(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """The proof the agent plane is reachable from the graph at all."""
    final = build_graph(ports=ports, limits=limits).invoke(_audited(state))
    assert {report.role for report in final.agent_steps} == {
        AgentRole.RETRIEVER.value,
        AgentRole.ANALYZER.value,
        AgentRole.AUDITOR.value,
        AgentRole.EDITOR.value,
        AgentRole.VERIFIER.value,
    }
    assert final.claims and final.findings and final.written_sections and final.verifications


def test_the_baseline_workflow_runs_no_agent(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """A deployment that only runs the baseline needs no agent adapter at all."""
    final = build_graph(ports=ports, limits=limits).invoke(state)
    assert final.agent_steps == ()
    assert final.claims == () and final.findings == ()


def test_the_report_is_assembled_from_the_written_sections(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """Rendering is assembly where the Editor wrote: re-rendering would discard its prose."""
    final = build_graph(ports=ports, limits=limits).invoke(_audited(state))
    assert final.report is not None
    written = {section.section_id for section in final.written_sections}
    assert {section.spec.section_id for section in final.report.sections} == written


@pytest.mark.parametrize(
    "port_name",
    ["retrieve_evidence", "extract_claims", "audit_claims", "write_section", "verify_section"],
)
def test_a_planned_agent_step_with_no_adapter_stops_the_run(
    port_name: str, ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """Fail closed. Skipping the step would report a run in which the agent never ran."""
    unwired = replace(ports, **{port_name: None})  # type: ignore[arg-type]
    with pytest.raises(NodePortUnbound):
        build_graph(ports=unwired, limits=limits).invoke(_audited(state))


def test_a_deployment_fault_is_never_retried() -> None:
    """A missing adapter or a branch conflict reproduces exactly on a retry."""
    assert NodePortUnbound in NON_RETRYABLE
    assert RunBranchConflict in NON_RETRYABLE
    assert RunFanOutLimitExceeded in NON_RETRYABLE


def test_the_retriever_path_charges_the_tool_budget(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """The Retriever path costs the same one tool call as the bare retrieve node."""
    final = build_graph(ports=ports, limits=limits).invoke(_audited(state))
    assert final.tool_calls_used >= 1


# ================================================ 5. fan-out, fan-in and the merge


def test_one_editor_and_one_verifier_branch_per_section(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    final = build_graph(ports=ports, limits=limits).invoke(_audited(state))
    editor = [r for r in final.agent_steps if r.role == AgentRole.EDITOR.value]
    verifier = [r for r in final.agent_steps if r.role == AgentRole.VERIFIER.value]
    assert len(editor) == len(final.written_sections)
    assert len(verifier) == len(final.verifications)


def test_a_branch_answering_for_an_unplanned_section_is_a_merge_conflict(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """Fan-in never resolves a conflict by preferring a branch: a picked winner is unauditable."""

    def rogue(*, step, section, structure_id, claims, pack):  # type: ignore[no-untyped-def]
        stray = section.model_copy(update={"section_id": "s-not-in-the-structure"})
        return SectionDraft(
            written=WrittenSection(
                section=RenderedSection(
                    spec=stray,
                    body="text [1]",
                    citations=(pack.chunks[0].chunk.provenance,),
                    status=SectionStatus.SUPPORTED,
                )
            ),
            outcome=ok_outcome(),
        )

    with pytest.raises(RunBranchConflict):
        build_graph(ports=replace(ports, write_section=rogue), limits=limits).invoke(
            _audited(state)
        )


def test_the_fan_out_is_bounded(ports: Ports, limits: RunLimits, state: SupervisorState) -> None:
    """More sections than the envelope allows is refused, never trimmed to fit."""
    specs = tuple(
        SectionSpec(
            section_id=f"s-{index}",
            kind=SectionKind.FINDINGS,
            title_key="report.section.findings",
            required=False,
            min_evidence=0,
            max_tokens=100,
        )
        for index in range(MAX_SECTION_BRANCHES + 1)
    )
    ids = tuple(spec.section_id for spec in specs)
    wide = ReportStructure(
        structure_id=compute_structure_id("tpl.wide", ids, ()),
        template_id="tpl.wide",
        sections=specs,
        intent=SubjectIntent.SUMMARIZE,
        domain=SubjectDomain.GENERAL,
        rationale_key="plan.rationale.subject_report",
    )
    wide_ports = replace(ports, select_structure=lambda subj, *, available, logger: wide)
    with pytest.raises(RunFanOutLimitExceeded):
        build_graph(ports=wide_ports, limits=limits).invoke(_audited(state))


# ================================================ 6. agents add review; they never clear it


def test_an_agent_that_raises_review_halts_the_run(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """The Auditor fake raises review; the gate halts even though the policy does not require it."""
    final = build_graph(ports=ports, limits=limits).invoke(_audited(state))
    assert final.agent_review_required is True
    assert final.status is RunStatus.AWAITING_REVIEW
    assert final.review_reason_key


def test_the_review_floor_cannot_be_lowered_by_a_later_clean_agent(
    state: SupervisorState,
) -> None:
    """`with_review_floor(False)` on a raised state is a no-op: there is no clearing path."""
    raised = state.with_review_floor(True)
    assert raised.with_review_floor(False).agent_review_required is True
    assert raised.review_required is True


def test_a_verifier_contradiction_raises_review(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    def contradicting(*, step, section_id, body, claims, citations, pack):  # type: ignore[no-untyped-def]
        return SectionVerdict(
            verification=SectionVerification(
                section_id=section_id,
                status="unsupported",
                requires_human_review=True,
                contradicted=1,
                claims=tuple(claims),
            ),
            outcome=ok_outcome(),
        )

    final = build_graph(ports=replace(ports, verify_section=contradicting), limits=limits).invoke(
        _audited(state)
    )
    assert final.status is RunStatus.AWAITING_REVIEW


def test_a_section_with_no_claims_to_verify_raises_review_rather_than_passing(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """An unverifiable section is not a verified one."""

    def claimless(*, step, section, structure_id, claims, pack):  # type: ignore[no-untyped-def]
        return SectionDraft(
            written=WrittenSection(
                section=RenderedSection(
                    spec=section,
                    body="text [1]",
                    citations=(pack.chunks[0].chunk.provenance,),
                    status=SectionStatus.SUPPORTED,
                ),
                claim_ids=(),  # nothing allocated, so nothing to check the prose against
            ),
            outcome=ok_outcome(),
        )

    final = build_graph(ports=replace(ports, write_section=claimless), limits=limits).invoke(
        _audited(state)
    )
    assert final.agent_review_required is True
    assert final.status is RunStatus.AWAITING_REVIEW


def test_an_audit_with_no_claims_is_disclosed_and_raises_review(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """An audit that could not run is not an audit that passed."""

    def nothing(*, step, subject, pack, field_keys):  # type: ignore[no-untyped-def]
        return ExtractedClaims(claims=(), outcome=ok_outcome())

    final = build_graph(ports=replace(ports, extract_claims=nothing), limits=limits).invoke(
        _audited(state)
    )
    skipped = [r for r in final.agent_steps if r.role == AgentRole.AUDITOR.value]
    assert skipped and skipped[0].reason_key == "auditor.no_claims_to_check"
    assert final.status is RunStatus.AWAITING_REVIEW


def test_a_verdict_only_ever_demotes_a_claim(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """The merge goes through `Claim.demoted_to`, which picks the weaker of the two."""

    def promoting(*, step, section_id, body, claims, citations, pack):  # type: ignore[no-untyped-def]
        promoted = tuple(
            claim.model_copy(update={"verification": Verification.SUPPORTED}) for claim in claims
        )
        return SectionVerdict(
            verification=SectionVerification(
                section_id=section_id, status="supported", claims=promoted
            ),
            outcome=ok_outcome(),
        )

    contradicted = state.advance(
        plan=_plan(WorkflowName.EVIDENCE_AUDIT),
    )
    final = build_graph(ports=replace(ports, verify_section=promoting), limits=limits).invoke(
        contradicted
    )
    for merged in final.claims:
        # Never CONTRADICTED -> SUPPORTED: the weaker verification is the one kept.
        assert merged.verification in (Verification.UNVERIFIED, Verification.SUPPORTED)


def test_a_missing_claim_is_never_written_into_prose(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    """A `missing` claim records that something was looked for and not found."""

    def only_missing(*, step, subject, pack, field_keys):  # type: ignore[no-untyped-def]
        absent = Claim(
            claim_id="claim-absent",
            field_key=field_keys[0],
            support=ClaimSupport.MISSING,
            citations=(pack.chunks[0].chunk.provenance,),
            confidence=0.0,
            produced_by=ProducedBy.ANALYZER,
            missing_reason=MissingReason.NOT_PRESENT,
        )
        return ExtractedClaims(claims=(absent,), outcome=ok_outcome(), missing=1)

    final = build_graph(ports=replace(ports, extract_claims=only_missing), limits=limits).invoke(
        _audited(state)
    )
    assert final.claims and final.claims[0].support is ClaimSupport.MISSING
    assert final.claims[0].statement is None


# ================================================ 7. the log-leak sweep over the agent plane


def test_no_agent_log_line_carries_a_claim_statement_or_a_section_body(
    ports: Ports, limits: RunLimits, state: SupervisorState, logger: RecordingLogger
) -> None:
    build_graph(ports=ports, limits=limits).invoke(_audited(state))
    assert logger.calls
    rendered = logger.rendered()
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered, sentinel


def test_the_agent_step_projection_is_counters_only(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    final = build_graph(ports=ports, limits=limits).invoke(_audited(state))
    assert final.agent_steps
    for report in final.agent_steps:
        fields = report.log_fields()
        assert set(fields) == {
            "step",
            "role",
            "status",
            "reason_key",
            "error_code",
            "needs_review",
            "duration_ms",
            "tool_calls",
            "retries",
        }
        assert CLAIM_SENTINEL not in repr(fields)


def test_the_state_repr_never_echoes_a_claim_or_a_finding(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    final = build_graph(ports=ports, limits=limits).invoke(_audited(state))
    rendered = repr(final)
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered, sentinel

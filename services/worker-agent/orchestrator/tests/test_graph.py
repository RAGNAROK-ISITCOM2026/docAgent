"""The graph runs end to end with fakes, and every bound actually ends the run."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

import pytest
from docagent_shared.context import RequestContext
from docagent_shared.errors import AuthorizationError, StructureSelectionError
from docagent_shared.evidence import EvidencePack, EvidenceProfile
from docagent_shared.report import Report, ReportStructure, SectionSpec
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent

from orchestrator.decision import CANONICAL_STEPS, PolicySnapshot, WorkflowName, WorkflowPlan
from orchestrator.errors import (
    GraphEngineUnavailable,
    NodeFailed,
    PlanValidationError,
    RunAdmissionRejected,
    RunDeadlineExceeded,
    RunStepLimitExceeded,
    RunToolCallLimitExceeded,
)
from orchestrator.graph import (
    GraphEngine,
    RunAdmission,
    build_graph,
    default_sequence,
    langgraph_available,
    resolve_engine,
)
from orchestrator.nodes import (
    NODE_REGISTRY,
    PLAN_SECTION_EVIDENCE,
    REFINE_SECTION_EVIDENCE,
    REVIEW_GATE,
    Ports,
    assert_query_resolved,
)
from orchestrator.state import NodeOutcome, RunLimits, RunStatus, SupervisorState

from .conftest import (
    PERSONAL_DATA_SENTINELS,
    FakeMonotonic,
    RecordingLogger,
    fake_resolve_query_terms,
)

PLAN_STEPS = (
    "analyse_subject",
    "retrieve",
    "profile_evidence",
    "select_structure",
    "render_report",
)
# What the graph actually walks: the plan steps plus the two structural nodes.
PIPELINE = (
    "analyse_subject",
    "retrieve",
    "profile_evidence",
    "select_structure",
    REFINE_SECTION_EVIDENCE,
    PLAN_SECTION_EVIDENCE,
    "render_report",
)


# --- wiring ------------------------------------------------------------------------------------


def test_sequence_is_the_pipeline_then_the_review_gate() -> None:
    assert default_sequence() == (*PIPELINE, REVIEW_GATE)
    assert tuple(step.value for step in CANONICAL_STEPS) == PLAN_STEPS
    assert set(default_sequence()) <= set(NODE_REGISTRY)


def test_structural_nodes_are_not_plan_steps() -> None:
    # Structural: no plan field can select them, so no plan can deselect them either.
    plan_steps = {step.value for step in CANONICAL_STEPS}
    assert REVIEW_GATE not in plan_steps
    assert PLAN_SECTION_EVIDENCE not in plan_steps
    assert REFINE_SECTION_EVIDENCE not in plan_steps


def test_section_evidence_is_refined_then_assigned_before_rendering() -> None:
    sequence = default_sequence()
    assert sequence.index("select_structure") < sequence.index(REFINE_SECTION_EVIDENCE)
    assert sequence.index(REFINE_SECTION_EVIDENCE) < sequence.index(PLAN_SECTION_EVIDENCE)
    assert sequence.index(PLAN_SECTION_EVIDENCE) == sequence.index("render_report") - 1


def test_langgraph_engine_fails_loudly_instead_of_falling_back(
    ports: Ports, limits: RunLimits
) -> None:
    with pytest.raises(GraphEngineUnavailable):
        build_graph(ports=ports, limits=limits, engine=GraphEngine.LANGGRAPH)
    assert langgraph_available() in (True, False)


def test_engine_defaults_to_sequential(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOCAGENT_GRAPH_ENGINE", raising=False)
    assert resolve_engine() is GraphEngine.SEQUENTIAL


# --- happy path --------------------------------------------------------------------------------


def test_graph_runs_end_to_end(
    ports: Ports, limits: RunLimits, state: SupervisorState, logger: RecordingLogger
) -> None:
    final = build_graph(ports=ports, limits=limits).invoke(state)

    assert final.status is RunStatus.COMPLETED
    assert final.subject is not None
    assert final.evidence is not None
    assert final.profile is not None
    assert final.structure is not None
    assert final.report is not None
    assert tuple(trace.node for trace in final.trace) == (*PIPELINE, REVIEW_GATE)
    assert all(trace.status == "ok" for trace in final.trace)
    assert final.steps_used == len(PIPELINE) + 1
    assert final.evidence.assignments  # every section has its own planned evidence
    assert state.status is RunStatus.PENDING  # the input state was not mutated


def test_every_node_is_narrated_started_then_finished(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    frames: list[tuple[str, str, str | None]] = []

    def record(event: str, step_id: str, error_code: str | None) -> None:
        frames.append((event, step_id, error_code))

    build_graph(ports=replace(ports, progress=record), limits=limits).invoke(state)

    expected = [
        frame
        for node in (*PIPELINE, REVIEW_GATE)
        for frame in (("step_started", node, None), ("step_finished", node, None))
    ]
    assert frames == expected


def test_a_failing_progress_call_never_fails_the_run(
    ports: Ports, limits: RunLimits, state: SupervisorState, logger: RecordingLogger
) -> None:
    def broken(event: str, step_id: str, error_code: str | None) -> None:
        raise ConnectionError("api down")

    final = build_graph(ports=replace(ports, progress=broken), limits=limits).invoke(state)

    assert final.status is RunStatus.COMPLETED


# --- human review ------------------------------------------------------------------------------


def test_review_gate_halts_and_never_auto_approves(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    reviewed = state.advance(
        policy=PolicySnapshot(
            review_required=True,
            rag_enabled=True,
            sensitivity=state.policy.sensitivity,
        ),
        plan=WorkflowPlan(
            workflow=WorkflowName.SUBJECT_REPORT,
            steps=CANONICAL_STEPS,
            review_required=True,
            review_reason_key="review.reason.policy_imposed",
            rationale_key="plan.rationale.subject_report",
        ),
    )
    final = build_graph(ports=ports, limits=limits).invoke(reviewed)

    assert final.status is RunStatus.AWAITING_REVIEW
    # Deliberate redundancy: a policy-imposed review must never end as COMPLETED. mypy narrows
    # from the line above and calls this vacuous; the assertion is kept as the explicit guard.
    assert final.status is not RunStatus.COMPLETED  # type: ignore[comparison-overlap]
    assert final.review_reason_key == "review.reason.policy_imposed"
    assert final.report is not None  # the report is surfaced for a person, not approved


def test_a_tampered_plan_cannot_skip_the_gate(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    # Policy says review; the plan claims otherwise. The gate reads policy OR plan.
    tampered = state.advance(
        policy=PolicySnapshot(
            review_required=True, rag_enabled=True, sensitivity=state.policy.sensitivity
        )
    )
    final = build_graph(ports=ports, limits=limits).invoke(tampered)
    assert final.status is RunStatus.AWAITING_REVIEW


def test_review_gate_outcome_is_explicit(
    ports: Ports, state: SupervisorState, report: object
) -> None:
    gate = NODE_REGISTRY[REVIEW_GATE]
    ready = state.advance(
        report=report,
        policy=PolicySnapshot(
            review_required=True, rag_enabled=True, sensitivity=state.policy.sensitivity
        ),
    )
    assert gate(ready, ports).outcome is NodeOutcome.HALT_FOR_REVIEW
    assert gate(state.advance(report=report), ports).outcome is NodeOutcome.OK


# --- bounds ------------------------------------------------------------------------------------


def test_step_cap_stops_the_run(ports: Ports, state: SupervisorState) -> None:
    capped = RunLimits(
        max_concurrent_runs=1,
        run_timeout_s=600.0,
        max_tool_calls=25,
        max_graph_steps=3,
        max_node_retries=0,
    )
    with pytest.raises(RunStepLimitExceeded):
        build_graph(ports=ports, limits=capped).invoke(state)


def test_run_deadline_stops_the_run(
    ports: Ports, limits: RunLimits, state: SupervisorState, monotonic: FakeMonotonic
) -> None:
    monotonic.step = 5.0  # every clock read advances 5s
    short = limits.model_copy(update={"run_timeout_s": 12.0})
    with pytest.raises(RunDeadlineExceeded):
        build_graph(ports=ports, limits=short).invoke(state)


def test_retry_budget_is_bounded(
    ports: Ports, state: SupervisorState, logger: RecordingLogger
) -> None:
    attempts = {"n": 0}

    def flaky_profile(pack: EvidencePack) -> EvidenceProfile:
        attempts["n"] += 1
        raise RuntimeError("transient port fault")

    limits = RunLimits(
        max_concurrent_runs=1,
        run_timeout_s=600.0,
        max_tool_calls=25,
        max_graph_steps=20,
        max_node_retries=2,
    )
    graph = build_graph(
        ports=replace(ports, profile_evidence=flaky_profile),
        limits=limits,
    )
    with pytest.raises(NodeFailed):
        graph.invoke(state)
    assert attempts["n"] == limits.max_node_retries + 1


def test_a_transient_fault_is_retried_then_succeeds(
    ports: Ports, limits: RunLimits, state: SupervisorState, profile: EvidenceProfile
) -> None:
    attempts = {"n": 0}

    def flaky_profile(pack: EvidencePack) -> EvidenceProfile:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("transient port fault")
        return profile

    graph = build_graph(
        ports=replace(ports, profile_evidence=flaky_profile),
        limits=limits,
    )
    final = graph.invoke(state)
    assert final.status is RunStatus.COMPLETED
    assert [t.status for t in final.trace if t.node == "profile_evidence"] == ["error", "ok"]


def test_an_authorization_refusal_is_never_retried(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    attempts = {"n": 0}

    def refusing_retrieve(subject: Subject, *, ctx: RequestContext, top_k: int) -> EvidencePack:
        attempts["n"] += 1
        raise AuthorizationError("acl_denied")

    graph = build_graph(
        ports=replace(ports, retrieve=refusing_retrieve),
        limits=limits,
    )
    with pytest.raises(AuthorizationError):
        graph.invoke(state)
    assert attempts["n"] == 1


def test_concurrent_run_cap_refuses_the_extra_run(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    admission = RunAdmission(1)
    with admission.slot():
        graph = build_graph(ports=ports, limits=limits, admission=admission)
        with pytest.raises(RunAdmissionRejected):
            graph.invoke(state)


# --- logging -----------------------------------------------------------------------------------


def test_no_log_call_carries_personal_data(
    ports: Ports, limits: RunLimits, state: SupervisorState, logger: RecordingLogger
) -> None:
    build_graph(ports=ports, limits=limits).invoke(state)

    assert logger.calls
    rendered = logger.rendered()
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered
    for _, _, fields in logger.calls:
        assert {"run_id", "correlation_id"} <= set(fields)
        assert not {"text", "subject", "body", "prompt", "response", "filename"} & set(fields)


def test_a_failing_node_logs_the_error_class_not_its_message(
    ports: Ports, limits: RunLimits, state: SupervisorState, logger: RecordingLogger
) -> None:
    secret = "LEAKY-EXCEPTION-MESSAGE-with-document-text"

    def leaky_render(
        structure: ReportStructure, *, pack: EvidencePack, ctx: RequestContext
    ) -> Report:
        raise RuntimeError(secret)

    graph = build_graph(
        ports=replace(ports, render_report=leaky_render),
        limits=limits,
    )
    with pytest.raises(NodeFailed):
        graph.invoke(state)

    rendered = logger.rendered()
    assert secret not in rendered
    assert "RuntimeError" in rendered


# --- unresolved template query keys ------------------------------------------------------------


def test_assert_query_resolved_refuses_a_template_key() -> None:
    with pytest.raises(PlanValidationError):
        assert_query_resolved("structurer.query.obligations")
    with pytest.raises(PlanValidationError):
        assert_query_resolved("  structurer.query.risks  ")


def test_assert_query_resolved_accepts_a_real_question_or_none() -> None:
    assert_query_resolved(None)
    assert_query_resolved("Quelles sont les obligations du bailleur ?")


def test_retrieve_refuses_an_unresolved_query_key_before_touching_the_store(
    ports: Ports, limits: RunLimits, state: SupervisorState, subject: Subject
) -> None:
    calls: list[object] = []

    def recording_retrieve(subject: Subject, *, ctx: RequestContext, top_k: int) -> EvidencePack:
        calls.append(subject)
        raise AssertionError("the store must not be reached")

    key_subject = subject.model_copy(update={"text": "structurer.query.obligations"})
    graph = build_graph(
        ports=replace(
            ports,
            analyse_subject=lambda text, *, language=None: key_subject,
            retrieve=recording_retrieve,
        ),
        limits=limits,
    )
    with pytest.raises(PlanValidationError):
        graph.invoke(state)
    assert calls == []


def test_a_template_query_key_never_reaches_retrieval(
    ports: Ports, limits: RunLimits, state: SupervisorState, structure: ReportStructure
) -> None:
    # The templates set evidence_query to an i18n key; this pipeline must not search for it.
    keyed = structure.model_copy(
        update={
            "sections": tuple(
                spec.model_copy(update={"evidence_query": "structurer.query.findings"})
                for spec in structure.sections
            )
        }
    )
    seen: list[str] = []

    def recording_retrieve(subject: Subject, *, ctx: RequestContext, top_k: int) -> EvidencePack:
        seen.append(subject.text)
        return ports.retrieve(subject, ctx=ctx, top_k=top_k)

    graph = build_graph(
        ports=replace(
            ports,
            retrieve=recording_retrieve,
            select_structure=lambda subj, *, available, logger: keyed,
        ),
        limits=limits,
    )
    final = graph.invoke(state)
    assert final.status is RunStatus.COMPLETED
    assert seen and all(not text.startswith("structurer.query.") for text in seen)


def test_section_assignments_bound_each_section_to_its_budget(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    budgeted = state.advance(request=state.request.model_copy(update={"per_section_evidence": 1}))
    final = build_graph(ports=ports, limits=limits).invoke(budgeted)
    assert final.evidence is not None
    assert final.structure is not None
    assert {a.section_id for a in final.evidence.assignments} == {
        spec.section_id for spec in final.structure.sections
    }
    assert all(len(a.chunk_ids) <= 1 for a in final.evidence.assignments)


# --- query resolution and bounded refinement ---------------------------------------------------


def _keyed(structure: ReportStructure, *keys: str) -> ReportStructure:
    """Give each section one of `keys`, cycling, so several sections can share a key."""
    return structure.model_copy(
        update={
            "sections": tuple(
                spec.model_copy(update={"evidence_query": keys[index % len(keys)]})
                for index, spec in enumerate(structure.sections)
            )
        }
    )


def test_resolution_runs_before_the_refinement_search(
    ports: Ports, limits: RunLimits, state: SupervisorState, structure: ReportStructure
) -> None:
    resolved: list[tuple[str, str]] = []
    refined: list[Mapping[str, tuple[str, ...]]] = []

    def recording_resolver(key: str, *, language: str) -> tuple[str, ...]:
        resolved.append((key, language))
        return fake_resolve_query_terms(key, language=language)

    def recording_refine(
        pack: EvidencePack,
        *,
        subject: Subject,
        query_terms: Mapping[str, tuple[str, ...]],
        ctx: RequestContext,
        top_k: int,
    ) -> EvidencePack:
        refined.append(query_terms)
        return pack

    graph = build_graph(
        ports=replace(
            ports,
            select_structure=lambda subj, *, available, logger: _keyed(
                structure, "structurer.query.findings"
            ),
            resolve_query_terms=recording_resolver,
            refine_evidence=recording_refine,
        ),
        limits=limits,
    )
    final = graph.invoke(state)

    assert final.status is RunStatus.COMPLETED
    # Resolved in the subject's language, once per distinct key.
    assert resolved == [("structurer.query.findings", "fr")]
    assert refined == [{"structurer.query.findings": ("constats", "conclusions")}]
    # Nothing key-shaped survived resolution.
    for terms in refined[0].values():
        assert all(not term.startswith("structurer.query.") for term in terms)


def test_sections_sharing_a_key_share_one_search(
    ports: Ports, limits: RunLimits, state: SupervisorState, section_spec: SectionSpec
) -> None:
    three = ReportStructure(
        structure_id="s-3",
        template_id="tpl.summarize.general",
        sections=tuple(
            section_spec.model_copy(update={"section_id": f"s-{index}", "evidence_query": key})
            for index, key in enumerate(
                (
                    "structurer.query.findings",
                    "structurer.query.findings",
                    "structurer.query.dates_and_events",
                )
            )
        ),
        intent=SubjectIntent.SUMMARIZE,
        domain=SubjectDomain.GENERAL,
        rationale_key="plan.rationale.subject_report",
        adapted=(),
    )
    searches: list[int] = []

    def counting_refine(
        pack: EvidencePack,
        *,
        subject: Subject,
        query_terms: Mapping[str, tuple[str, ...]],
        ctx: RequestContext,
        top_k: int,
    ) -> EvidencePack:
        searches.append(len(query_terms))
        return pack

    graph = build_graph(
        ports=replace(
            ports,
            select_structure=lambda subj, *, available, logger: three,
            refine_evidence=counting_refine,
        ),
        limits=limits,
    )
    final = graph.invoke(state)

    assert searches == [2]  # three sections, two distinct keys
    assert final.tool_calls_used == 3  # one main retrieval plus two refinements


def test_tool_call_cap_refuses_the_refinement(
    ports: Ports, state: SupervisorState, structure: ReportStructure
) -> None:
    tight = RunLimits(
        max_concurrent_runs=1,
        run_timeout_s=600.0,
        max_tool_calls=1,  # the main retrieval consumes it
        max_graph_steps=20,
        max_node_retries=0,
    )
    graph = build_graph(
        ports=replace(
            ports,
            select_structure=lambda subj, *, available, logger: _keyed(
                structure, "structurer.query.findings"
            ),
        ),
        limits=tight,
    )
    with pytest.raises(RunToolCallLimitExceeded):
        graph.invoke(state)


def test_no_evidence_query_means_no_refinement_search(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    called: list[object] = []

    def recording_refine(
        pack: EvidencePack,
        *,
        subject: Subject,
        query_terms: Mapping[str, tuple[str, ...]],
        ctx: RequestContext,
        top_k: int,
    ) -> EvidencePack:
        called.append({"subject": subject, "query_terms": query_terms, "ctx": ctx, "top_k": top_k})
        return pack

    graph = build_graph(
        ports=replace(ports, refine_evidence=recording_refine),
        limits=limits,
    )
    final = graph.invoke(state)
    assert called == []
    assert final.tool_calls_used == 1


def test_an_unknown_query_key_fails_closed_and_is_not_retried(
    ports: Ports, limits: RunLimits, state: SupervisorState, structure: ReportStructure
) -> None:
    attempts = {"n": 0}

    def resolver(key: str, *, language: str) -> tuple[str, ...]:
        attempts["n"] += 1
        return fake_resolve_query_terms(key, language=language)

    graph = build_graph(
        ports=replace(
            ports,
            select_structure=lambda subj, *, available, logger: _keyed(
                structure, "structurer.query.does_not_exist"
            ),
            resolve_query_terms=resolver,
        ),
        limits=limits,
    )
    with pytest.raises(StructureSelectionError):
        graph.invoke(state)
    assert attempts["n"] == 1  # a packaging fault is never retried


def test_an_unsupported_language_fails_closed(
    ports: Ports,
    limits: RunLimits,
    state: SupervisorState,
    structure: ReportStructure,
    subject: Subject,
) -> None:
    graph = build_graph(
        ports=replace(
            ports,
            analyse_subject=lambda text, *, language=None: subject.model_copy(
                update={"language": "de"}
            ),
            select_structure=lambda subj, *, available, logger: _keyed(
                structure, "structurer.query.findings"
            ),
        ),
        limits=limits,
    )
    with pytest.raises(StructureSelectionError):
        graph.invoke(state)


def test_an_incoming_state_cannot_widen_a_limit(
    ports: Ports, limits: RunLimits, state: SupervisorState
) -> None:
    generous = state.advance(
        limits=limits.model_copy(update={"max_graph_steps": 9999, "max_tool_calls": 9999})
    )
    final = build_graph(ports=ports, limits=limits).invoke(generous)
    assert final.limits == limits

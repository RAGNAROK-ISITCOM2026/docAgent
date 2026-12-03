"""The Decision Maker selects a workflow and cannot widen anything else."""

from __future__ import annotations

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import CorpusBlockedError
from docagent_shared.evidence import Sensitivity
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent
from pydantic import ValidationError

from orchestrator.decision import (
    CANONICAL_STEPS,
    FORBIDDEN_PLAN_FIELDS,
    LOW_CONFIDENCE,
    DecisionMaker,
    PolicySnapshot,
    WorkflowName,
    WorkflowPlan,
    WorkflowStep,
    assert_plan_grants_nothing,
    assert_preserves_review,
)
from orchestrator.errors import PlanValidationError

from .conftest import PERSONAL_DATA_SENTINELS, SUBJECT_SENTINEL, RecordingLogger


def _subject(
    *,
    text: str = SUBJECT_SENTINEL,
    language: str = "fr",
    intent: SubjectIntent = SubjectIntent.SUMMARIZE,
    domain: SubjectDomain = SubjectDomain.GENERAL,
    entities: tuple[str, ...] = ("clause",),
    confidence: float = 0.82,
) -> Subject:
    return Subject(
        text=text,
        language=language,
        intent=intent,
        domain=domain,
        entities=entities,
        confidence=confidence,
    )


# --- escalation is structurally impossible -----------------------------------------------------


def test_plan_schema_carries_no_authority() -> None:
    assert_plan_grants_nothing()
    assert not set(WorkflowPlan.model_fields) & FORBIDDEN_PLAN_FIELDS


def test_plan_rejects_a_smuggled_authority_field() -> None:
    for field in ("roles", "permissions", "tools", "tool_allowlist", "max_steps", "timeout_s"):
        with pytest.raises(ValidationError):
            WorkflowPlan(
                workflow=WorkflowName.SUBJECT_REPORT,
                steps=CANONICAL_STEPS,
                review_required=False,
                rationale_key="k",
                # An unknown field name is the subject of the test: extra="forbid" must refuse
                # any smuggled authority field, so no typed call can express it.
                **{field: ["platform_admin"]},  # type: ignore[arg-type]
            )


def test_plan_rejects_a_step_outside_the_allowlist() -> None:
    with pytest.raises(ValidationError):
        WorkflowPlan(
            workflow=WorkflowName.SUBJECT_REPORT,
            # Deliberately outside WorkflowStep: the allowlist validator is what must reject it.
            steps=("shell_exec",),  # type: ignore[arg-type]
            review_required=False,
            rationale_key="k",
        )


def test_plan_rejects_duplicate_and_reordered_steps() -> None:
    with pytest.raises(ValidationError):
        WorkflowPlan(
            workflow=WorkflowName.SUBJECT_REPORT,
            steps=(WorkflowStep.RETRIEVE, WorkflowStep.ANALYSE_SUBJECT),
            review_required=False,
            rationale_key="k",
        )
    with pytest.raises(ValidationError):
        WorkflowPlan(
            workflow=WorkflowName.SUBJECT_REPORT,
            steps=(WorkflowStep.RETRIEVE, WorkflowStep.RETRIEVE),
            review_required=False,
            rationale_key="k",
        )


def test_plan_is_frozen(plan: WorkflowPlan) -> None:
    with pytest.raises(ValidationError):
        plan.review_required = False


def test_decision_maker_never_touches_the_caller_roles(
    ctx: RequestContext, logger: RecordingLogger
) -> None:
    policy = PolicySnapshot(
        review_required=False, rag_enabled=True, sensitivity=Sensitivity.INTERNAL
    )
    before = ctx.roles
    DecisionMaker(policy=policy, logger=logger).choose_workflow(_subject(), ctx=ctx)
    assert ctx.roles == before == frozenset({Role.READER})


# --- the review a policy imposes cannot be removed ---------------------------------------------


def test_policy_review_is_always_preserved(ctx: RequestContext, logger: RecordingLogger) -> None:
    policy = PolicySnapshot(review_required=True, rag_enabled=True, sensitivity=Sensitivity.PUBLIC)
    maker = DecisionMaker(policy=policy, logger=logger)
    for intent in SubjectIntent:
        for confidence in (0.0, 0.44, 0.9, 1.0):
            plan = maker.choose_workflow(_subject(intent=intent, confidence=confidence), ctx=ctx)
            assert plan.review_required is True
            assert plan.review_reason_key == "review.reason.policy_imposed"


def test_assert_preserves_review_rejects_a_downgraded_plan() -> None:
    policy = PolicySnapshot(review_required=True, rag_enabled=True, sensitivity=Sensitivity.PUBLIC)
    tampered = WorkflowPlan(
        workflow=WorkflowName.SUBJECT_REPORT,
        steps=CANONICAL_STEPS,
        review_required=False,
        rationale_key="k",
    )
    with pytest.raises(PlanValidationError):
        assert_preserves_review(tampered, policy)


def test_review_required_demands_a_reason_key() -> None:
    with pytest.raises(ValidationError):
        WorkflowPlan(
            workflow=WorkflowName.SUBJECT_REPORT,
            steps=CANONICAL_STEPS,
            review_required=True,
            review_reason_key=None,
            rationale_key="k",
        )


@pytest.mark.parametrize(
    ("intent", "expected"),
    [
        (SubjectIntent.AUDIT, "review.reason.person_affecting_intent"),
        (SubjectIntent.RISK, "review.reason.person_affecting_intent"),
        (SubjectIntent.DECISION, "review.reason.person_affecting_intent"),
        (SubjectIntent.SUMMARIZE, None),
    ],
)
def test_person_affecting_intents_impose_review(
    intent: SubjectIntent,
    expected: str | None,
    ctx: RequestContext,
    logger: RecordingLogger,
    policy: PolicySnapshot,
) -> None:
    plan = DecisionMaker(policy=policy, logger=logger).choose_workflow(
        _subject(intent=intent), ctx=ctx
    )
    assert plan.review_reason_key == expected
    assert plan.review_required is (expected is not None)


def test_sensitive_corpus_imposes_review(ctx: RequestContext, logger: RecordingLogger) -> None:
    policy = PolicySnapshot(
        review_required=False, rag_enabled=True, sensitivity=Sensitivity.SENSITIVE
    )
    plan = DecisionMaker(policy=policy, logger=logger).choose_workflow(_subject(), ctx=ctx)
    assert plan.review_reason_key == "review.reason.sensitivity"


def test_low_confidence_imposes_review(
    ctx: RequestContext, logger: RecordingLogger, policy: PolicySnapshot
) -> None:
    plan = DecisionMaker(policy=policy, logger=logger).choose_workflow(
        _subject(confidence=LOW_CONFIDENCE - 0.01), ctx=ctx
    )
    assert plan.review_reason_key == "review.reason.low_subject_confidence"


# --- determinism, fail-closed, logging ---------------------------------------------------------


def test_same_input_gives_the_same_plan(
    ctx: RequestContext, logger: RecordingLogger, policy: PolicySnapshot
) -> None:
    maker = DecisionMaker(policy=policy, logger=logger)
    first = maker.choose_workflow(_subject(), ctx=ctx)
    second = maker.choose_workflow(_subject(), ctx=ctx)
    assert first == second
    assert first.steps == CANONICAL_STEPS


def test_rag_disabled_blocks_the_corpus(ctx: RequestContext, logger: RecordingLogger) -> None:
    policy = PolicySnapshot(
        review_required=False, rag_enabled=False, sensitivity=Sensitivity.INTERNAL
    )
    with pytest.raises(CorpusBlockedError):
        DecisionMaker(policy=policy, logger=logger).choose_workflow(_subject(), ctx=ctx)


def test_decision_log_has_no_personal_data(
    ctx: RequestContext, logger: RecordingLogger, policy: PolicySnapshot
) -> None:
    DecisionMaker(policy=policy, logger=logger).choose_workflow(_subject(), ctx=ctx)
    assert logger.calls
    rendered = logger.rendered()
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered
    for _, _, fields in logger.calls:
        assert "text" not in fields
        assert "subject" not in fields

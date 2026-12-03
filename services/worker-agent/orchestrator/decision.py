"""Decision Maker: it selects a workflow and nothing else."""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal

from docagent_shared.context import RequestContext
from docagent_shared.errors import CorpusBlockedError
from docagent_shared.evidence import Sensitivity
from docagent_shared.ports import LoggerPort
from docagent_shared.subject import Subject, SubjectIntent
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import PlanValidationError

PLAN_VERSION: Final = 1

# Confidence gate of the shared contract: below this the baseline structure is used.
LOW_CONFIDENCE = 0.45

# A result that can affect a person is reviewed by a human who can change the decision.
REVIEW_IMPOSED_INTENTS: frozenset[SubjectIntent] = frozenset(
    {SubjectIntent.AUDIT, SubjectIntent.RISK, SubjectIntent.DECISION}
)

REVIEW_IMPOSED_SENSITIVITY: frozenset[Sensitivity] = frozenset(
    {Sensitivity.CONFIDENTIAL, Sensitivity.SENSITIVE}
)


class WorkflowName(StrEnum):
    SUBJECT_REPORT = "subject_report"


class WorkflowStep(StrEnum):
    ANALYSE_SUBJECT = "analyse_subject"
    RETRIEVE = "retrieve"
    PROFILE_EVIDENCE = "profile_evidence"
    SELECT_STRUCTURE = "select_structure"
    RENDER_REPORT = "render_report"


# The only step sequence this workflow may contain. A plan is a selection inside it, never an
# extension of it: the review gate is NOT a step, it is a structural terminal node of the graph.
CANONICAL_STEPS: tuple[WorkflowStep, ...] = (
    WorkflowStep.ANALYSE_SUBJECT,
    WorkflowStep.RETRIEVE,
    WorkflowStep.PROFILE_EVIDENCE,
    WorkflowStep.SELECT_STRUCTURE,
    WorkflowStep.RENDER_REPORT,
)

# Names a plan must never carry. Asserted structurally by assert_plan_grants_nothing().
FORBIDDEN_PLAN_FIELDS: frozenset[str] = frozenset(
    {
        "acl",
        "allowlist",
        "budget",
        "capabilities",
        "credentials",
        "deadline_s",
        "egress",
        "grant",
        "grants",
        "max_nodes",
        "max_steps",
        "max_tool_calls",
        "permission",
        "permissions",
        "privileges",
        "role",
        "roles",
        "scope",
        "scopes",
        "secrets",
        "skip_review",
        "timeout_s",
        "token",
        "tool",
        "tool_allowlist",
        "tools",
    }
)


class PolicySnapshot(BaseModel):
    """Tenant policy as captured when the run command was created."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    review_required: bool
    rag_enabled: bool
    # Unknown sensitivity is mapped to SENSITIVE by the caller, per the fail-closed rule.
    sensitivity: Sensitivity


class WorkflowPlan(BaseModel):
    """The Decision Maker's only output: which workflow runs, in which order, reviewed or not.

    It carries no role, permission, tool, credential or limit field, so there is nothing in it to
    widen. Limits come from the environment (RunLimits) and the review gate is wired into the
    graph, not into the plan.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_version: Literal[1] = PLAN_VERSION
    workflow: WorkflowName
    steps: tuple[WorkflowStep, ...]
    review_required: bool
    review_reason_key: str | None = None
    rationale_key: str = Field(min_length=1)

    @field_validator("steps")
    @classmethod
    def _steps_are_allowlisted_and_ordered(
        cls, value: tuple[WorkflowStep, ...]
    ) -> tuple[WorkflowStep, ...]:
        if not value:
            raise ValueError("plan_has_no_step")
        if len(set(value)) != len(value):
            raise ValueError("plan_repeats_a_step")
        order = {step: index for index, step in enumerate(CANONICAL_STEPS)}
        unknown = [step for step in value if step not in order]
        if unknown:
            raise ValueError("plan_step_outside_allowlist")
        if [order[step] for step in value] != sorted(order[step] for step in value):
            raise ValueError("plan_step_out_of_canonical_order")
        return value

    @model_validator(mode="after")
    def _review_is_motivated(self) -> WorkflowPlan:
        if self.review_required and not self.review_reason_key:
            raise ValueError("review_required_without_reason_key")
        return self


def assert_plan_grants_nothing(model: type[BaseModel] = WorkflowPlan) -> None:
    """Fail if a future field would let a plan carry a right, a tool or a limit."""
    offending = sorted(set(model.model_fields) & FORBIDDEN_PLAN_FIELDS)
    if offending:
        raise PlanValidationError("plan_schema_carries_authority")


def assert_preserves_review(plan: WorkflowPlan, policy: PolicySnapshot) -> None:
    """A plan may raise a review requirement; it may never lower one policy imposes."""
    if policy.review_required and not plan.review_required:
        raise PlanValidationError("plan_dropped_mandatory_review")


class DecisionMaker:
    """Deterministic routing: same subject plus same policy gives the same plan."""

    def __init__(self, *, policy: PolicySnapshot, logger: LoggerPort) -> None:
        assert_plan_grants_nothing()
        self._policy = policy
        self._logger = logger

    def choose_workflow(self, subject: Subject, *, ctx: RequestContext) -> WorkflowPlan:
        # Fail closed: without tenant-enabled RAG there is no corpus to report on.
        if not self._policy.rag_enabled:
            raise CorpusBlockedError("rag_not_enabled_for_corpus")

        review_reason_key = self._review_reason(subject)
        plan = WorkflowPlan(
            workflow=WorkflowName.SUBJECT_REPORT,
            steps=CANONICAL_STEPS,
            review_required=review_reason_key is not None,
            review_reason_key=review_reason_key,
            rationale_key=f"plan.rationale.{WorkflowName.SUBJECT_REPORT.value}",
        )
        assert_preserves_review(plan, self._policy)

        self._logger.info(
            "decision.plan_selected",
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            tenant_id=ctx.tenant_id,
            workflow=plan.workflow.value,
            step_count=len(plan.steps),
            review_required=plan.review_required,
            intent=subject.intent.value,
            domain=subject.domain.value,
            confidence=round(subject.confidence, 2),
            language=subject.language,
        )
        return plan

    def _review_reason(self, subject: Subject) -> str | None:
        """First matching reason wins, policy before heuristics, so the result is stable."""
        if self._policy.review_required:
            return "review.reason.policy_imposed"
        if self._policy.sensitivity in REVIEW_IMPOSED_SENSITIVITY:
            return "review.reason.sensitivity"
        if subject.intent in REVIEW_IMPOSED_INTENTS:
            return "review.reason.person_affecting_intent"
        if subject.confidence < LOW_CONFIDENCE:
            return "review.reason.low_subject_confidence"
        return None

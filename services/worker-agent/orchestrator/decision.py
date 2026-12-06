"""Decision Maker: it selects a workflow and nothing else."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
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
    """The workflows the rules may select. A name outside this enum cannot be planned."""

    # Structure-driven report over retrieved evidence. No contracted agent runs.
    SUBJECT_REPORT = "subject_report"
    # Claims extracted by the Analyzer, written by the Editor, checked by the Verifier.
    CITED_ANALYSIS = "cited_analysis"
    # As above plus the Auditor. Selected where a result can affect a person.
    EVIDENCE_AUDIT = "evidence_audit"


class WorkflowStep(StrEnum):
    ANALYSE_SUBJECT = "analyse_subject"
    RETRIEVE = "retrieve"
    # Retrieval through the Retriever agent's contract instead of the bare rag port: bounded
    # top-k, an evidence budget, and the ACL re-checked on exactly the chunks it hands out.
    RETRIEVE_EVIDENCE = "retrieve_evidence"
    PROFILE_EVIDENCE = "profile_evidence"
    SELECT_STRUCTURE = "select_structure"
    EXTRACT_CLAIMS = "extract_claims"
    AUDIT_CLAIMS = "audit_claims"
    WRITE_SECTIONS = "write_sections"
    VERIFY_SECTIONS = "verify_sections"
    RENDER_REPORT = "render_report"


# The canonical order of every step any workflow may contain. A plan is a selection inside its
# workflow, never an extension of it: the review gate is NOT a step, it is a structural terminal
# node of the graph. Order is global so one comparison answers "is this plan in canonical order".
STEP_ORDER: tuple[WorkflowStep, ...] = (
    WorkflowStep.ANALYSE_SUBJECT,
    WorkflowStep.RETRIEVE,
    WorkflowStep.RETRIEVE_EVIDENCE,
    WorkflowStep.PROFILE_EVIDENCE,
    WorkflowStep.SELECT_STRUCTURE,
    WorkflowStep.EXTRACT_CLAIMS,
    WorkflowStep.AUDIT_CLAIMS,
    WorkflowStep.WRITE_SECTIONS,
    WorkflowStep.VERIFY_SECTIONS,
    WorkflowStep.RENDER_REPORT,
)

# The steps of the baseline workflow. Kept under its original name because it is the sequence the
# graph has always run and the one a low-confidence subject falls back to.
CANONICAL_STEPS: tuple[WorkflowStep, ...] = (
    WorkflowStep.ANALYSE_SUBJECT,
    WorkflowStep.RETRIEVE,
    WorkflowStep.PROFILE_EVIDENCE,
    WorkflowStep.SELECT_STRUCTURE,
    WorkflowStep.RENDER_REPORT,
)

# What each workflow is allowed to contain. A plan naming a step outside its own workflow is
# refused: this is what stops a `subject_report` plan from reaching an agent step, and a
# `cited_analysis` plan from quietly dropping the Verifier by renaming its workflow.
WORKFLOW_STEPS: Mapping[WorkflowName, tuple[WorkflowStep, ...]] = {
    WorkflowName.SUBJECT_REPORT: CANONICAL_STEPS,
    WorkflowName.CITED_ANALYSIS: (
        WorkflowStep.ANALYSE_SUBJECT,
        WorkflowStep.RETRIEVE_EVIDENCE,
        WorkflowStep.PROFILE_EVIDENCE,
        WorkflowStep.SELECT_STRUCTURE,
        WorkflowStep.EXTRACT_CLAIMS,
        WorkflowStep.WRITE_SECTIONS,
        WorkflowStep.VERIFY_SECTIONS,
        WorkflowStep.RENDER_REPORT,
    ),
    WorkflowName.EVIDENCE_AUDIT: (
        WorkflowStep.ANALYSE_SUBJECT,
        WorkflowStep.RETRIEVE_EVIDENCE,
        WorkflowStep.PROFILE_EVIDENCE,
        WorkflowStep.SELECT_STRUCTURE,
        WorkflowStep.EXTRACT_CLAIMS,
        WorkflowStep.AUDIT_CLAIMS,
        WorkflowStep.WRITE_SECTIONS,
        WorkflowStep.VERIFY_SECTIONS,
        WorkflowStep.RENDER_REPORT,
    ),
}

# Intents whose answer rests on checked claims rather than on a structure over raw passages.
CLAIM_GROUNDED_INTENTS: frozenset[SubjectIntent] = frozenset(
    {
        SubjectIntent.EXTRACT,
        SubjectIntent.COMPARE,
        SubjectIntent.TIMELINE,
        SubjectIntent.PROCEDURE,
    }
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
    """Tenant policy as captured when the run command was created.

    The last four fields are the corpus's **recorded GDPR grounds**, and they are here because
    without them no run retrieves anything: `rag.filters` refuses a missing policy, which is the
    no-legal-basis-no-corpus rule in force rather than described. They are optional and default
    to None because None is the honest value for "the producer supplied none", and None *keeps*
    the refusal -- see `runtime.corpus_policy_from`. Making them required would turn a producer
    that has not caught up into a crash instead of a refusal, and a refusal is what the rule
    actually asks for.

    This shape is the worker's to own: the API declares `RunCommandEnvelope.policy` as an opaque
    mapping precisely so the orchestrator's model stays the single definition of it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    review_required: bool
    rag_enabled: bool
    # Unknown sensitivity is mapped to SENSITIVE by the caller, per the fail-closed rule.
    sensitivity: Sensitivity
    # The corpus this run may read, and the grounds on which it may. `rag_enabled` above is the
    # tenant's per-corpus opt-in and is reused here rather than duplicated.
    corpus_id: str | None = None
    legal_basis: str | None = None
    purpose: str | None = None
    # A corpus cap. It can only LOWER a role ceiling, never raise one.
    max_sensitivity: Sensitivity | None = None
    # Whether this run has a bound extraction port (an activated LLM target AND a wired adapter).
    # Set by the worker from what it actually built, never trusted from the stored command, so a
    # command cannot claim an extractor the worker does not have. None means "not decided" and
    # keeps the original rule table unchanged; see `DecisionMaker._workflow_for`.
    llm_extraction_enabled: bool | None = None

    @property
    def has_corpus_grounds(self) -> bool:
        """Whether a corpus policy can be built at all. Blank is absent, not satisfied."""
        return all(
            value is not None and value.strip()
            for value in (self.corpus_id, self.legal_basis, self.purpose)
        )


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
        order = {step: index for index, step in enumerate(STEP_ORDER)}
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

    @model_validator(mode="after")
    def _steps_belong_to_their_workflow(self) -> WorkflowPlan:
        """A step is only selectable inside the workflow that declares it."""
        allowed = WORKFLOW_STEPS.get(self.workflow)
        if allowed is None:  # unreachable: `workflow` is a closed enum, every member is mapped
            raise ValueError("plan_names_an_unmapped_workflow")
        if not set(self.steps) <= set(allowed):
            raise ValueError("plan_step_outside_its_workflow")
        return self

    @property
    def plan_id(self) -> str:
        """Deterministic identity of this plan: same decision, same id, no field to tamper with.

        A property rather than a field, so `assert_plan_grants_nothing()` keeps inspecting a
        schema that has nothing in it to widen.
        """
        payload = "\x1f".join(
            [
                str(self.plan_version),
                self.workflow.value,
                *[step.value for step in self.steps],
                "review" if self.review_required else "no_review",
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]

    def log_fields(self) -> dict[str, object]:
        """Identifiers, counts and catalogue keys. A rationale key is a key, never prose."""
        return {
            "plan_id": self.plan_id,
            "plan_version": self.plan_version,
            "workflow": self.workflow.value,
            "step_count": len(self.steps),
            "steps": [step.value for step in self.steps],
            "review_required": self.review_required,
            "review_reason_key": self.review_reason_key,
            "rationale_key": self.rationale_key,
        }


def assert_plan_grants_nothing(model: type[BaseModel] = WorkflowPlan) -> None:
    """Fail if a future field would let a plan carry a right, a tool or a limit."""
    offending = sorted(set(model.model_fields) & FORBIDDEN_PLAN_FIELDS)
    if offending:
        raise PlanValidationError("plan_schema_carries_authority")


def assert_preserves_review(plan: WorkflowPlan, policy: PolicySnapshot) -> None:
    """A plan may raise a review requirement; it may never lower one policy imposes."""
    if policy.review_required and not plan.review_required:
        raise PlanValidationError("plan_dropped_mandatory_review")


def reconcile_plan(
    stored: WorkflowPlan, derived: WorkflowPlan, policy: PolicySnapshot
) -> WorkflowPlan:
    """Reconcile the plan the API stored with the one the rules derive now.

    The rules are the authority (ADR 0012), so **the derived workflow always wins**. The stored
    plan contributes exactly two things, and both only ever tighten the run:

    * its step selection, kept when it is a subset of the derived workflow's steps — so a stored
      plan can narrow what runs, never add a step the rules did not select;
    * its review requirement, taken as part of a floor with the derived plan and the policy
      snapshot, so no combination of the three can land below any one of them.

    A stored plan naming a different workflow is **superseded, not refused**. The direction is
    what makes that safe: the rules are re-evaluated against the same policy snapshot, and when
    they disagree with a stored plan it is because the policy or the rules now call for *more*
    scrutiny — `evidence_audit` over `subject_report` adds the Auditor and the Verifier. Refusing
    instead would mean every in-flight run dies the moment the rule table is deployed, which
    trades a real outage for no security gain. The substitution is logged by the caller
    (`agent.plan_superseded`), so it is auditable rather than silent.
    """
    if stored.plan_version != derived.plan_version:
        # Versions are a contract, not a heuristic: two different plan schemas cannot be merged.
        raise PlanValidationError("stored_plan_version_mismatch")

    steps = stored.steps if set(stored.steps) <= set(derived.steps) else derived.steps
    review_required = stored.review_required or derived.review_required or policy.review_required
    reason_key = stored.review_reason_key or derived.review_reason_key
    if review_required and not reason_key:
        # A review with no recorded reason is not auditable, and policy_imposed is the honest
        # default when the floor came from the policy snapshot rather than from either plan.
        reason_key = "review.reason.policy_imposed"

    reconciled = WorkflowPlan(
        plan_version=derived.plan_version,
        workflow=derived.workflow,
        steps=steps,
        review_required=review_required,
        review_reason_key=reason_key if review_required else None,
        rationale_key=derived.rationale_key,
    )
    # Checked against both sources of an imposed review, so neither can be the one that is lost.
    assert_preserves_review(reconciled, policy)
    assert_preserves_review(
        reconciled,
        policy.model_copy(update={"review_required": derived.review_required}),
    )
    assert_preserves_review(
        reconciled,
        policy.model_copy(update={"review_required": stored.review_required}),
    )
    return reconciled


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

        workflow = self._workflow_for(subject)
        review_reason_key = self._review_reason(subject)
        plan = WorkflowPlan(
            workflow=workflow,
            steps=WORKFLOW_STEPS[workflow],
            review_required=review_reason_key is not None,
            review_reason_key=review_reason_key,
            rationale_key=f"plan.rationale.{workflow.value}",
        )
        assert_preserves_review(plan, self._policy)

        self._logger.info(
            "decision.plan_selected",
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            tenant_id=ctx.tenant_id,
            **plan.log_fields(),
            intent=subject.intent.value,
            domain=subject.domain.value,
            confidence=round(subject.confidence, 2),
            language=subject.language,
        )
        return plan

    def _workflow_for(self, subject: Subject) -> WorkflowName:
        """The rule table, then one adjustment for whether claims can be extracted at all.

        With an extractor bound, the baseline is upgraded to `cited_analysis`: the question is
        answered by cited claims the Verifier checks, which is strictly more scrutiny than a
        structure over raw passages, and the review reason chosen by `_review_reason` is kept.
        Without one, a claim-grounded workflow would be refused at `extract_claims` with
        `NodePortUnbound`, so it falls back to the baseline; the review floor is unaffected
        because `_review_reason` does not depend on the workflow.
        """
        workflow = self._rule_table(subject)
        enabled = self._policy.llm_extraction_enabled
        if enabled is True and workflow is WorkflowName.SUBJECT_REPORT:
            return WorkflowName.CITED_ANALYSIS
        if enabled is False and workflow is not WorkflowName.SUBJECT_REPORT:
            return WorkflowName.SUBJECT_REPORT
        return workflow

    def _rule_table(self, subject: Subject) -> WorkflowName:
        """First matching rule wins; the order is the whole specification of the routing.

        Deterministic by construction: the inputs are the subject's classification and the policy
        snapshot, both captured before the run. Nothing read from a document, a passage or a model
        reaches this method, so retrieved content cannot change which workflow executes.
        """
        # Ambiguity routes to the baseline, as ADR 0012 requires. It is checked first because an
        # intent read from a question we barely understood is not a basis for a heavier workflow.
        if subject.confidence < LOW_CONFIDENCE:
            return WorkflowName.SUBJECT_REPORT
        # A result that can affect a person gets the audited path: the Auditor raises findings and
        # the Verifier checks every written sentence against its claim. Both only ever *add*
        # review; neither can clear the gate.
        if subject.intent in REVIEW_IMPOSED_INTENTS:
            return WorkflowName.EVIDENCE_AUDIT
        # Confidential and Sensitive corpora get per-claim provenance and verification too: an
        # unsupported sentence in a sensitive report is the expensive kind of mistake.
        if self._policy.sensitivity in REVIEW_IMPOSED_SENSITIVITY:
            return WorkflowName.EVIDENCE_AUDIT
        if subject.intent in CLAIM_GROUNDED_INTENTS:
            return WorkflowName.CITED_ANALYSIS
        return WorkflowName.SUBJECT_REPORT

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

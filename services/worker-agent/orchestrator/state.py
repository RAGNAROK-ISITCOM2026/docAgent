"""Versioned supervisor state and the environment-sourced run limits."""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum
from typing import Final, Literal, Self

from docagent_shared.context import RequestContext
from docagent_shared.errors import FieldInvariantError
from docagent_shared.evidence import EvidencePack, EvidenceProfile
from docagent_shared.ids import CorrelationId, RunId, TenantId
from docagent_shared.report import RenderedSection, Report, ReportStructure
from docagent_shared.subject import Subject
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    field_validator,
)

# The supervisor carries agent outputs between nodes, so it has to name their types. Imported
# from `agents.base.contract` rather than `agents.base`, which would pull in the Tool Broker and
# the runtime for a module that only needs two shapes.
from agents.base.contract import Claim, Finding

from .decision import PolicySnapshot, WorkflowPlan
from .errors import PlanValidationError

STATE_VERSION: Final = 1

# Defaults mirror infra/capacity/thresholds.md; the deployed values come from the environment.
_DEFAULT_LIMITS: Mapping[str, str] = {
    "AGENT_MAX_CONCURRENT_RUNS": "2",
    "AGENT_RUN_TIMEOUT_SECONDS": "600",
    "AGENT_MAX_TOOL_CALLS": "25",
    # 24, not 12. The longest workflow (`evidence_audit`) is 9 plan steps plus the two structural
    # evidence nodes plus the review gate = 12 nodes, and every *attempt* counts as a step. At 12
    # the workflow fitted exactly, with no headroom for a single retry, so one transient port
    # fault ended the run with RunStepLimitExceeded instead of retrying it. 24 leaves the longest
    # workflow its 12 nodes plus 12 retry attempts and still stops a retry storm dead. A graph
    # step costs CPU, not resident memory, so this does not move the RAM envelope.
    "AGENT_MAX_GRAPH_STEPS": "24",
    "AGENT_MAX_NODE_RETRIES": "2",
}


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    AWAITING_REVIEW = "awaiting_review"
    COMPLETED = "completed"
    FAILED = "failed"


class NodeOutcome(StrEnum):
    OK = "ok"
    HALT_FOR_REVIEW = "halt_for_review"


class RunLimits(BaseModel):
    """Bounded everything: concurrency, wall-clock, graph steps, retries, tool calls."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_concurrent_runs: PositiveInt
    run_timeout_s: PositiveFloat
    max_tool_calls: PositiveInt
    max_graph_steps: PositiveInt
    max_node_retries: NonNegativeInt

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        source = os.environ if env is None else env

        def read(name: str) -> str:
            return source.get(name) or _DEFAULT_LIMITS[name]

        return cls(
            max_concurrent_runs=int(read("AGENT_MAX_CONCURRENT_RUNS")),
            run_timeout_s=float(read("AGENT_RUN_TIMEOUT_SECONDS")),
            max_tool_calls=int(read("AGENT_MAX_TOOL_CALLS")),
            max_graph_steps=int(read("AGENT_MAX_GRAPH_STEPS")),
            max_node_retries=int(read("AGENT_MAX_NODE_RETRIES")),
        )


class ReportRequest(BaseModel):
    """The run input. The subject text is a user question: repr-hidden so it cannot be echoed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subject_text: str = Field(repr=False)
    language: str | None = None
    top_k: PositiveInt = 12
    # Per-section citation budget, so one section cannot claim the whole pack.
    per_section_evidence: PositiveInt = 6

    @field_validator("subject_text")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        # Not a ValueError: a pydantic ValidationError would echo the user's question.
        if not value.strip():
            raise FieldInvariantError("subject_text_empty")
        return value


class NodeTrace(BaseModel):
    """One node attempt: identifiers, status, duration and counts only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str
    status: str
    attempt: PositiveInt
    duration_ms: NonNegativeInt
    error_class: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)


class AgentStepReport(BaseModel):
    """What one bounded agent invocation cost and how it ended. Loggable in full.

    This is the whole of what the supervisor records about an agent run: the role, the outcome
    status, a catalogue reason key, the review flag and the usage counters. No prompt, no
    response, no statement, no excerpt — an LLM trace carries identifiers and numbers only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    step: str
    role: str
    status: str
    reason_key: str | None = None
    error_code: str | None = None
    needs_review: bool = False
    duration_ms: NonNegativeInt = 0
    tool_calls: NonNegativeInt = 0
    retries: NonNegativeInt = 0

    def log_fields(self) -> dict[str, object]:
        return dict(self.model_dump())


class WrittenSection(BaseModel):
    """One section the Editor agent produced, as the graph carries it between nodes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Generated prose over document content: personal data, so it never enters a repr or a log.
    section: RenderedSection = Field(repr=False)
    needs_review: bool = False
    reason_key: str | None = None
    inferred_claim_count: NonNegativeInt = 0
    claim_ids: tuple[str, ...] = ()

    @property
    def section_id(self) -> str:
        return self.section.spec.section_id

    def log_fields(self) -> dict[str, object]:
        return {
            **self.section.log_fields(),
            "needs_review": self.needs_review,
            "reason_key": self.reason_key,
            "inferred_claim_count": self.inferred_claim_count,
            "claim_count": len(self.claim_ids),
        }


class SectionVerification(BaseModel):
    """The Verifier's verdict for one section, plus the claims it demoted.

    Only `claims` can carry text, and it is repr-hidden for the same reason a claim's statement
    is: it is document-derived. The counters are the part that may be logged.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    section_id: str
    status: str
    requires_human_review: bool = False
    supported: NonNegativeInt = 0
    partial: NonNegativeInt = 0
    unsupported: NonNegativeInt = 0
    contradicted: NonNegativeInt = 0
    uncited_sentences: NonNegativeInt = 0
    # The same claims the Verifier was handed, after `apply_verdicts`. Demotion only.
    claims: tuple[Claim, ...] = Field(default=(), repr=False)

    def log_fields(self) -> dict[str, object]:
        return {
            "section_id": self.section_id,
            "section_status": self.status,
            "requires_human_review": self.requires_human_review,
            "supported": self.supported,
            "partial": self.partial,
            "unsupported": self.unsupported,
            "contradicted": self.contradicted,
            "uncited_sentences": self.uncited_sentences,
            "claim_count": len(self.claims),
        }


class SupervisorState(BaseModel):
    """Immutable run state. A node returns a new state; nothing is mutated in place.

    The text-bearing fields are repr=False: a stray repr(state) in a log line cannot leak the
    subject question, a chunk excerpt or a rendered section body.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    state_version: Literal[1] = STATE_VERSION
    ctx: RequestContext
    policy: PolicySnapshot
    plan: WorkflowPlan
    request: ReportRequest = Field(repr=False)
    # The graph overwrites this with its own environment-sourced limits at invoke(), so a caller
    # cannot widen a bound by handing in a generous state.
    limits: RunLimits
    status: RunStatus = RunStatus.PENDING
    steps_used: NonNegativeInt = 0
    tool_calls_used: NonNegativeInt = 0
    trace: tuple[NodeTrace, ...] = ()
    review_reason_key: str | None = None
    failure_code: str | None = None

    subject: Subject | None = Field(default=None, repr=False)
    evidence: EvidencePack | None = Field(default=None, repr=False)
    profile: EvidenceProfile | None = None
    structure: ReportStructure | None = Field(default=None, repr=False)
    report: Report | None = Field(default=None, repr=False)

    # --- agent outputs. Empty on the workflows that run no agent. ---
    claims: tuple[Claim, ...] = Field(default=(), repr=False)
    findings: tuple[Finding, ...] = Field(default=(), repr=False)
    written_sections: tuple[WrittenSection, ...] = Field(default=(), repr=False)
    verifications: tuple[SectionVerification, ...] = ()
    agent_steps: tuple[AgentStepReport, ...] = ()
    # Raised by an agent outcome, an Auditor finding or a Verifier verdict. There is deliberately
    # no path that clears it: an agent may add a review, never remove one.
    agent_review_required: bool = False

    @property
    def review_required(self) -> bool:
        """The review floor: policy, plan and agents, in that order of authority.

        `or` on purpose, in one place, so no caller can read a narrower answer than the gate does.
        """
        return (
            self.policy.review_required
            or self.plan.review_required
            or self.agent_review_required
        )

    def with_review_floor(self, raised: bool, **changes: object) -> Self:
        """Raise the agent review floor. `and not`-free: False can never lower a standing True."""
        return self.advance(
            agent_review_required=self.agent_review_required or raised, **changes
        )

    def claim(self, claim_id: str) -> Claim | None:
        for existing in self.claims:
            if existing.claim_id == claim_id:
                return existing
        return None

    @property
    def run_id(self) -> RunId:
        return self.ctx.run_id

    @property
    def correlation_id(self) -> CorrelationId:
        return self.ctx.correlation_id

    @property
    def tenant_id(self) -> TenantId:
        return self.ctx.tenant_id

    def advance(self, **changes: object) -> Self:
        unknown = sorted(set(changes) - set(type(self).model_fields))
        if unknown:
            raise PlanValidationError("state_unknown_field")
        return self.model_copy(update=changes)

    def record(self, trace: NodeTrace, **changes: object) -> Self:
        """Count the attempt as a graph step, so retries are bounded by the same cap."""
        return self.advance(steps_used=self.steps_used + 1, trace=(*self.trace, trace), **changes)

    def log_fields(self) -> dict[str, object]:
        """The only projection of this state that may reach a log line."""
        return {
            **self.ctx.log_fields(),
            "state_version": self.state_version,
            "status": self.status.value,
            "workflow": self.plan.workflow.value,
            "steps_used": self.steps_used,
            "tool_calls_used": self.tool_calls_used,
            "review_required": self.review_required,
            "chunk_count": self.profile.chunk_count if self.profile else 0,
            "section_count": len(self.structure.sections) if self.structure else 0,
            "claim_count": len(self.claims),
            "finding_count": len(self.findings),
            "written_section_count": len(self.written_sections),
            "agent_step_count": len(self.agent_steps),
        }

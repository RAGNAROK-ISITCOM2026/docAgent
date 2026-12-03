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
from docagent_shared.report import Report, ReportStructure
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

from .decision import PolicySnapshot, WorkflowPlan
from .errors import PlanValidationError

STATE_VERSION: Final = 1

# Defaults mirror infra/capacity/thresholds.md; the deployed values come from the environment.
_DEFAULT_LIMITS: Mapping[str, str] = {
    "AGENT_MAX_CONCURRENT_RUNS": "2",
    "AGENT_RUN_TIMEOUT_SECONDS": "600",
    "AGENT_MAX_TOOL_CALLS": "25",
    "AGENT_MAX_GRAPH_STEPS": "12",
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
            "steps_used": self.steps_used,
            "tool_calls_used": self.tool_calls_used,
            "review_required": self.policy.review_required or self.plan.review_required,
            "chunk_count": self.profile.chunk_count if self.profile else 0,
            "section_count": len(self.structure.sections) if self.structure else 0,
        }

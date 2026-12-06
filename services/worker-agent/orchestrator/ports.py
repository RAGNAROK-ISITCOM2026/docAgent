"""Protocols for everything outside this unit: the queue, the stored run command, the callback.

No client is constructed here and none is a dependency. The runtime image injects the real
adapters; the tests inject fakes. That is what lets this unit import and be fully tested with no
broker, no database and no network — the same arrangement as `worker-ocr/worker_ocr/ports.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Literal, Protocol, runtime_checkable

from docagent_shared.context import RequestContext, Role
from docagent_shared.ids import RunId, TenantId
from pydantic import BaseModel, ConfigDict, Field

from .decision import PolicySnapshot, WorkflowPlan
from .nodes import Ports
from .state import ReportRequest, RunStatus


class QueueMessage(BaseModel):
    """One delivery. `body` is the raw JSON of an `agent.runs` message: references only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    delivery_tag: str
    body: bytes = Field(repr=False)
    redelivered: bool = False


@runtime_checkable
class ConsumerPort(Protocol):
    def next_message(self, *, timeout_seconds: float) -> QueueMessage | None: ...

    def ack(self, delivery_tag: str) -> None: ...

    def nack(self, delivery_tag: str, *, requeue: bool) -> None: ...


class LlmTarget(BaseModel):
    """The one provider and model this run may call, as resolved by the API at command read.

    It sits beside the plan, never inside it: a plan carries no credential, budget or timeout
    (`decision.FORBIDDEN_PLAN_FIELDS`). `key_ref_name` is the NAME of the secret in this worker's
    environment, never its value; `adapters/llm_keys.py` decides whether that name may be read.
    Only the platform-key mode is implemented, so anything else is refused at validation.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_id: Literal["anthropic"]
    mode: Literal["C_platform_key"]
    model_id: str = Field(min_length=1, max_length=128)
    base_url: str | None = Field(default=None, max_length=512)
    key_ref_name: str = Field(min_length=1, max_length=128)
    max_output_tokens: int = Field(ge=1, le=128_000)
    timeout_seconds: int = Field(ge=1, le=300)
    max_retries: int = Field(ge=0, le=5)
    # Per-run ceilings. Checked before every call against the worst case, debited after.
    max_run_tokens: int = Field(ge=1)
    max_run_cost_micros: int = Field(ge=1)

    def log_fields(self) -> dict[str, object]:
        return {"provider": self.provider_id, "model": self.model_id, "llm_mode": self.mode}


class RunInput(BaseModel):
    """The stored run command behind `plan_ref`, fetched over an authenticated internal call.

    The subject question and the plan never travel on the bus, so they are read here instead.
    `request` is repr-hidden because it holds the user's question.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    request: ReportRequest = Field(repr=False)
    policy: PolicySnapshot
    plan: WorkflowPlan
    # The caller's effective roles and ACL version at the moment the run command was created.
    # The worker re-checks, never widens: `RequestContext.requires_content_access()` runs before
    # the graph, and retrieval re-checks the result after the store answers.
    roles: frozenset[Role]
    acl_version: str = Field(min_length=1)
    # The LLM target, or None with the API's reason. None is the normal answer when the tenant has
    # activated no provider: the run then uses only deterministic agents. Never a fallback.
    llm: LlmTarget | None = None
    llm_refusal_code: str | None = Field(default=None, max_length=64)

    def log_fields(self) -> dict[str, object]:
        return {
            "llm_bound": self.llm is not None,
            "llm_refusal_code": self.llm_refusal_code,
            "acl_version": self.acl_version,
            "role_count": len(self.roles),
            "review_required": self.policy.review_required,
            "rag_enabled": self.policy.rag_enabled,
            "sensitivity": str(self.policy.sensitivity),
            "plan_step_count": len(self.plan.steps),
        }


@runtime_checkable
class RunInputPort(Protocol):
    """GET /internal/v1/runs/{run_id}/command. PostgreSQL stays the source of truth.

    Raises `RunInputUnavailable` when the command cannot be read, which the worker treats as
    transient and retries; an authorization refusal must surface as `AuthorizationError`, which
    is a verdict and is never retried.
    """

    def fetch(self, plan_ref: str, *, run_id: RunId, tenant_id: TenantId) -> RunInput: ...


@runtime_checkable
class RunLedgerPort(Protocol):
    """Idempotency on `run_id`, owned by PostgreSQL.

    `claim` returns False when this run has already reached a terminal state, so a redelivery is
    acknowledged instead of executed a second time. A worker that crashed mid-run leaves the
    claim open, and the ledger's own lease expiry is what makes it claimable again — this worker
    never decides that a foreign claim is stale.
    """

    def claim(self, run_id: RunId, *, tenant_id: TenantId, attempt: int) -> bool: ...

    def finish(
        self, run_id: RunId, *, tenant_id: TenantId, status: RunStatus, failure_code: str | None
    ) -> None: ...


@runtime_checkable
class RunCallbackPort(Protocol):
    """PATCH /internal/v1/runs/{run_id}. The worker reports; it never writes tenant content."""

    def report(self, payload: Mapping[str, object]) -> None: ...


@runtime_checkable
class RunOutputPort(Protocol):
    """PUT /internal/v1/runs/{run_id}/outputs: the report, claims and findings a run produced.

    Called before the ledger settles the run, so a run is never reported done with its outputs
    missing. `RunInputUnavailable` is transient (requeue); `RunOutputRejected` is terminal.
    """

    def publish(
        self, run_id: RunId, *, tenant_id: TenantId, outputs: Mapping[str, object]
    ) -> None: ...


@runtime_checkable
class RunProgressPort(Protocol):
    """POST /internal/v1/runs/{run_id}/progress: one frame per graph node. Best effort."""

    def node(
        self,
        identity: Mapping[str, object],
        *,
        event: str,
        step_id: str,
        error_code: str | None = None,
    ) -> None: ...


# The runtime image binds the real retrieval, rendering and logging adapters per run, because the
# corpus policy and the ACL scope are run-scoped. Keeping this a factory is what keeps the
# consumer free of any knowledge of `rag/`, `export/` or a vector client.
PortsFactory = Callable[[RequestContext, RunInput], Ports]


__all__ = [
    "ConsumerPort",
    "LlmTarget",
    "PortsFactory",
    "QueueMessage",
    "RunCallbackPort",
    "RunInput",
    "RunInputPort",
    "RunLedgerPort",
    "RunOutputPort",
    "RunProgressPort",
]

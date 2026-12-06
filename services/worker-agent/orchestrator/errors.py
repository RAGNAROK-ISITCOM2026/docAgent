"""Typed orchestrator failures. Business/domain errors live in docagent_shared.errors."""

from __future__ import annotations

from typing import ClassVar

from docagent_shared.errors import DocAgentError


class PlanValidationError(DocAgentError):
    """A plan is malformed, or it tried to drop a review that policy imposes."""

    code: ClassVar[str] = "plan_validation_failed"


class RunAdmissionRejected(DocAgentError):
    """AGENT_MAX_CONCURRENT_RUNS is saturated; the run is refused, not queued in-process."""

    code: ClassVar[str] = "run_admission_rejected"


class RunStepLimitExceeded(DocAgentError):
    """The graph step cap was reached, so a cycle or a retry storm cannot spin."""

    code: ClassVar[str] = "run_step_limit_exceeded"


class RunDeadlineExceeded(DocAgentError):
    """AGENT_RUN_TIMEOUT_SECONDS elapsed between nodes."""

    code: ClassVar[str] = "run_deadline_exceeded"


class RunToolCallLimitExceeded(DocAgentError):
    """AGENT_MAX_TOOL_CALLS is exhausted; a refinement search is refused, never skipped quietly."""

    code: ClassVar[str] = "run_tool_call_limit_exceeded"


class RunFanOutLimitExceeded(DocAgentError):
    """A fan-out node was asked for more branches than the envelope allows.

    Refused, not trimmed: silently writing a subset of the planned sections would ship a report
    that looks complete and is not.
    """

    code: ClassVar[str] = "run_fanout_limit_exceeded"


class NodePortUnbound(DocAgentError):
    """A planned step has no adapter bound to it, so the run stops instead of skipping it.

    Fail closed. A skipped step is the worst outcome available here: the run would report success
    while the Auditor, the Verifier or the Editor never ran.
    """

    code: ClassVar[str] = "node_port_unbound"


class RunBranchConflict(DocAgentError):
    """Fan-in found two branch outputs that cannot both be true. Never merged by preference."""

    code: ClassVar[str] = "run_branch_conflict"


class NodeFailed(DocAgentError):
    """A node exhausted its retry budget. Carries the error class name, never its message."""

    code: ClassVar[str] = "node_failed"


class GraphEngineUnavailable(DocAgentError):
    """The requested graph engine is not available. There is no silent fallback."""

    code: ClassVar[str] = "graph_engine_unavailable"


class RunContractError(DocAgentError):
    """An `agent.runs` delivery broke its contract. Never requeued: a replay replays the bug.

    Carries field names and error types only. A pydantic ValidationError message echoes the
    rejected input, which on this queue could be a user question or a document excerpt.
    """

    code: ClassVar[str] = "run_contract_violation"


class RunInputUnavailable(DocAgentError):
    """The stored run command behind `plan_ref` could not be read. Transient: retryable."""

    code: ClassVar[str] = "run_input_unavailable"


class WorkerConfigError(DocAgentError):
    """The consumer configuration is refused at startup. A bad budget is never a warning."""

    code: ClassVar[str] = "worker_config_invalid"


class LlmProviderRefused(DocAgentError):
    """The provider refused the call (auth, bad request, safety refusal) or no key is usable.

    Terminal: a replay sends the same request and pays again for the same refusal.
    """

    code: ClassVar[str] = "llm_provider_refused"


class LlmProviderUnavailable(DocAgentError):
    """Timeout, connection failure, 429 or 5xx. Transient, bounded by the node and run retries."""

    code: ClassVar[str] = "llm_provider_unavailable"


class LlmBudgetExceeded(DocAgentError):
    """The per-run call, token or cost budget would be exceeded. Terminal: never retried."""

    code: ClassVar[str] = "llm_budget_exceeded"


class LlmOutputTruncated(DocAgentError):
    """The answer hit `max_tokens`, so the structured output is incomplete. Terminal."""

    code: ClassVar[str] = "llm_output_truncated"


class RunOutputRejected(DocAgentError):
    """The API refused the run's outputs (422): a contract or provenance defect. Terminal."""

    code: ClassVar[str] = "run_output_rejected"

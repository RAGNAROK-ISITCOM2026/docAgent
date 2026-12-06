"""Graph assembly and the bounded run loop."""

from __future__ import annotations

import importlib.util
import os
import re
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from enum import StrEnum
from typing import Protocol

from docagent_shared.errors import (
    AuthorizationError,
    CorpusBlockedError,
    StructureSelectionError,
    TenantIsolationError,
)

from .decision import CANONICAL_STEPS, WorkflowPlan, WorkflowStep
from .errors import (
    GraphEngineUnavailable,
    LlmBudgetExceeded,
    LlmOutputTruncated,
    LlmProviderRefused,
    NodeFailed,
    NodePortUnbound,
    PlanValidationError,
    RunAdmissionRejected,
    RunBranchConflict,
    RunDeadlineExceeded,
    RunFanOutLimitExceeded,
    RunStepLimitExceeded,
    RunToolCallLimitExceeded,
)
from .nodes import (
    NODE_REGISTRY,
    PLAN_SECTION_EVIDENCE,
    REFINE_SECTION_EVIDENCE,
    REVIEW_GATE,
    Node,
    NodeResult,
    Ports,
)
from .state import NodeOutcome, NodeTrace, RunLimits, RunStatus, SupervisorState

ENGINE_ENV_VAR = "DOCAGENT_GRAPH_ENGINE"

# A security or policy refusal is a verdict, never a transient fault: it is never retried.
NON_RETRYABLE: tuple[type[Exception], ...] = (
    AuthorizationError,
    TenantIsolationError,
    CorpusBlockedError,
    # An unknown template query key or an unsupported language is a packaging fault, not a fault
    # a retry can clear.
    StructureSelectionError,
    PlanValidationError,
    RunStepLimitExceeded,
    RunDeadlineExceeded,
    RunToolCallLimitExceeded,
    RunAdmissionRejected,
    # A planned step with no adapter, a fan-out beyond the envelope and a branch conflict are all
    # deployment or packaging faults. A retry reproduces each one exactly.
    NodePortUnbound,
    RunFanOutLimitExceeded,
    RunBranchConflict,
    # An LLM refusal, a spent budget or a truncated answer: a retry pays again for the same end.
    LlmProviderRefused,
    LlmBudgetExceeded,
    LlmOutputTruncated,
)


class GraphEngine(StrEnum):
    SEQUENTIAL = "sequential"
    LANGGRAPH = "langgraph"


def langgraph_available() -> bool:
    return importlib.util.find_spec("langgraph") is not None


class CompiledGraph(Protocol):
    def invoke(self, state: SupervisorState) -> SupervisorState: ...


class RunAdmission:
    """Caps concurrent runs in this process at AGENT_MAX_CONCURRENT_RUNS."""

    def __init__(self, max_concurrent_runs: int) -> None:
        self._semaphore = threading.BoundedSemaphore(max_concurrent_runs)

    @contextmanager
    def slot(self) -> Iterator[None]:
        # Refuse rather than queue: the durable queue is RabbitMQ, not this process.
        if not self._semaphore.acquire(blocking=False):
            raise RunAdmissionRejected("agent_max_concurrent_runs_reached")
        try:
            yield
        finally:
            self._semaphore.release()


class SequentialGraph:
    """Deterministic runner: bounded steps, retries and wall-clock.

    The node order is the plan's own, resolved by `sequence_for(state.plan)` at `invoke()`. That
    is what makes the Decision Maker's output load-bearing rather than decorative: a plan that
    selects `evidence_audit` runs the Auditor and the Verifier, and one that selects the baseline
    workflow runs neither. An explicit `sequence` overrides it and exists for tests only.
    """

    def __init__(
        self,
        *,
        ports: Ports,
        limits: RunLimits,
        admission: RunAdmission,
        sequence: Sequence[str] | None = None,
    ) -> None:
        self._ports = ports
        self._limits = limits
        self._admission = admission
        self._sequence = None if sequence is None else tuple(sequence)

    def sequence_of(self, state: SupervisorState) -> tuple[str, ...]:
        return self._sequence if self._sequence is not None else sequence_for(state.plan)

    def invoke(self, state: SupervisorState) -> SupervisorState:
        with self._admission.slot():
            deadline = self._ports.monotonic() + self._limits.run_timeout_s
            # The graph's env-sourced limits win: an incoming state cannot widen a bound.
            state = state.advance(status=RunStatus.RUNNING, limits=self._limits)
            sequence = self.sequence_of(state)
            self._ports.logger.info(
                "graph.run_started", node_count=len(sequence), **state.log_fields()
            )

            for name in sequence:
                self._check_bounds(state, deadline)
                result = self._run_node(name, state, deadline)
                state = result.state
                if result.outcome is NodeOutcome.HALT_FOR_REVIEW:
                    break

            self._ports.logger.info("graph.run_finished", **state.log_fields())
            return state

    def _check_bounds(self, state: SupervisorState, deadline: float) -> None:
        if state.steps_used >= self._limits.max_graph_steps:
            raise RunStepLimitExceeded("agent_max_graph_steps_reached")
        if self._ports.monotonic() >= deadline:
            raise RunDeadlineExceeded("agent_run_timeout_seconds_reached")

    def _narrate(self, event: str, name: str, error_code: str | None = None) -> None:
        """Tell the stream about a node. A lost frame is logged; it never fails the run."""
        progress = self._ports.progress
        if progress is None:
            return
        try:
            progress(event, name, error_code)
        except Exception as exc:  # noqa: BLE001 - narration must not change the outcome.
            self._ports.logger.warn(
                "graph.progress_not_reported", node=name, error_class=type(exc).__name__
            )

    def _run_node(self, name: str, state: SupervisorState, deadline: float) -> NodeResult:
        node: Node = NODE_REGISTRY[name]
        attempt = 0
        self._narrate("step_started", name)

        while True:
            attempt += 1
            self._check_bounds(state, deadline)
            started = self._ports.monotonic()
            try:
                result = node(state, self._ports)
            except NON_RETRYABLE as exc:
                self._ports.logger.error(
                    "graph.node_refused",
                    node=name,
                    attempt=attempt,
                    error_class=type(exc).__name__,
                    **state.log_fields(),
                )
                self._narrate("step_failed", name, _error_code_of(exc))
                raise
            except Exception as exc:  # noqa: BLE001 - any port fault is bounded by the budget
                # Only the class name is kept: an exception message can echo document content.
                error_class = type(exc).__name__
                state = state.record(self._trace(name, "error", attempt, started, error_class))
                self._ports.logger.warn(
                    "graph.node_failed",
                    node=name,
                    attempt=attempt,
                    error_class=error_class,
                    **state.log_fields(),
                )
                if attempt > self._limits.max_node_retries:
                    self._narrate("step_failed", name, "node_retry_budget_exhausted")
                    raise NodeFailed(f"node_retry_budget_exhausted:{name}") from None
                continue

            state = result.state.record(self._trace(name, "ok", attempt, started))
            self._ports.logger.info(
                "graph.node_completed", node=name, attempt=attempt, **state.log_fields()
            )
            self._narrate("step_finished", name)
            return NodeResult(state, result.outcome)

    def _trace(
        self,
        name: str,
        status: str,
        attempt: int,
        started: float,
        error_class: str | None = None,
    ) -> NodeTrace:
        return NodeTrace(
            node=name,
            status=status,
            attempt=attempt,
            duration_ms=max(0, int((self._ports.monotonic() - started) * 1000)),
            error_class=error_class,
        )


_ERROR_CODE_SHAPE = re.compile(r"^[a-z_]{1,64}$")


def _error_code_of(exc: BaseException) -> str | None:
    """The exception's own code when it has a stream-safe one; otherwise none, never a message."""
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) and _ERROR_CODE_SHAPE.match(code) else None


def _expand(steps: Sequence[WorkflowStep]) -> tuple[str, ...]:
    """Insert the structural nodes a plan can neither select nor remove, then the review gate.

    Query resolution plus the refinement search, then section-evidence assignment, go immediately
    before the first node that *consumes* a per-section assignment: `write_sections` where the
    Editor runs, `render_report` otherwise. Without them `EvidencePack.for_section()` falls back
    to the whole ranked pack and every section cites everything.
    """
    selected = tuple(steps)
    anchor = (
        WorkflowStep.WRITE_SECTIONS
        if WorkflowStep.WRITE_SECTIONS in selected
        else WorkflowStep.RENDER_REPORT
    )
    ordered: list[str] = []
    for step in selected:
        if step is anchor:
            ordered.extend((REFINE_SECTION_EVIDENCE, PLAN_SECTION_EVIDENCE))
        ordered.append(step.value)
    # Terminal and structural: the gate is not a step, so no plan can drop it.
    ordered.append(REVIEW_GATE)
    return tuple(ordered)


def sequence_for(plan: WorkflowPlan) -> tuple[str, ...]:
    """The node sequence a plan executes. The plan selects; it never extends.

    Every name returned is a key of `NODE_REGISTRY` because `plan.steps` is a closed enum
    validated against its own workflow, so a plan cannot name a node — or a tool — that does not
    exist. Asserted below rather than assumed: a registry gap is a deployment fault, not a
    silently shorter run.
    """
    sequence = _expand(plan.steps)
    missing = [name for name in sequence if name not in NODE_REGISTRY]
    if missing:
        raise PlanValidationError("plan_step_has_no_node")
    return sequence


def default_sequence() -> tuple[str, ...]:
    """The baseline workflow's sequence: its five steps plus the three structural nodes."""
    return _expand(CANONICAL_STEPS)


def resolve_engine(engine: GraphEngine | None = None) -> GraphEngine:
    if engine is not None:
        return engine
    return GraphEngine(os.environ.get(ENGINE_ENV_VAR) or GraphEngine.SEQUENTIAL.value)


def build_graph(
    *,
    ports: Ports,
    limits: RunLimits | None = None,
    engine: GraphEngine | None = None,
    admission: RunAdmission | None = None,
    sequence: Sequence[str] | None = None,
) -> CompiledGraph:
    """Compile the runner. The node order comes from the plan at `invoke()` unless `sequence` is
    given, which is a test seam: in production the Decision Maker's plan decides what runs."""
    resolved = resolve_engine(engine)
    effective = limits or RunLimits.from_env()

    if resolved is GraphEngine.LANGGRAPH:
        # No silent fallback: LangGraph is an optional extra and this adapter is not written yet.
        raise GraphEngineUnavailable(
            "langgraph_runner_not_implemented"
            if langgraph_available()
            else "langgraph_not_installed"
        )

    return SequentialGraph(
        ports=ports,
        limits=effective,
        admission=admission or RunAdmission(effective.max_concurrent_runs),
        # None, not default_sequence(): leaving it unset is what lets the plan decide.
        sequence=sequence,
    )

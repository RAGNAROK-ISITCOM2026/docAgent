"""Graph assembly and the bounded run loop."""

from __future__ import annotations

import importlib.util
import os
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

from .decision import CANONICAL_STEPS, WorkflowStep
from .errors import (
    GraphEngineUnavailable,
    NodeFailed,
    PlanValidationError,
    RunAdmissionRejected,
    RunDeadlineExceeded,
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
    """Deterministic runner: fixed node order, bounded steps, retries and wall-clock."""

    def __init__(
        self,
        *,
        ports: Ports,
        limits: RunLimits,
        admission: RunAdmission,
        sequence: Sequence[str],
    ) -> None:
        self._ports = ports
        self._limits = limits
        self._admission = admission
        self._sequence = tuple(sequence)

    def invoke(self, state: SupervisorState) -> SupervisorState:
        with self._admission.slot():
            deadline = self._ports.monotonic() + self._limits.run_timeout_s
            # The graph's env-sourced limits win: an incoming state cannot widen a bound.
            state = state.advance(status=RunStatus.RUNNING, limits=self._limits)
            self._ports.logger.info("graph.run_started", **state.log_fields())

            for name in self._sequence:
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

    def _run_node(self, name: str, state: SupervisorState, deadline: float) -> NodeResult:
        node: Node = NODE_REGISTRY[name]
        attempt = 0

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
                    raise NodeFailed(f"node_retry_budget_exhausted:{name}") from None
                continue

            state = result.state.record(self._trace(name, "ok", attempt, started))
            self._ports.logger.info(
                "graph.node_completed", node=name, attempt=attempt, **state.log_fields()
            )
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


def default_sequence() -> tuple[str, ...]:
    """The five plan steps, with the three structural nodes the plan cannot select or remove.

    Query resolution plus refinement search, then section-evidence assignment, are inserted before
    rendering; the review gate terminates the run.
    """
    ordered: list[str] = []
    for step in CANONICAL_STEPS:
        if step is WorkflowStep.RENDER_REPORT:
            ordered.extend((REFINE_SECTION_EVIDENCE, PLAN_SECTION_EVIDENCE))
        ordered.append(step.value)
    ordered.append(REVIEW_GATE)
    return tuple(ordered)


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
    """Wire analyse_subject -> retrieve -> profile_evidence -> select_structure -> render_report,
    then the review gate."""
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
        sequence=sequence or default_sequence(),
    )

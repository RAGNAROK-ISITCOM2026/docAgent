"""The `docagent.agent.runs` consumer: one run at a time, idempotent on `run_id`, hard caps.

What this file is responsible for, and nothing else:

* parse one delivery (`runs.AgentRunJob`), refusing a contract breach to the DLQ;
* claim the `run_id` so a redelivery is acknowledged instead of executed twice;
* read the stored run command behind `plan_ref` — the question and the plan are never on the bus;
* re-validate the stored plan before trusting it, and narrow the budgets to the VPS envelope;
* run the graph, then report the terminal status and release the claim.

Concurrency is bounded twice on purpose: `AGENT_MAX_CONCURRENT_RUNS` caps runs inside the graph's
own admission gate, and this loop consumes serially with a prefetch of 1. The durable queue is
RabbitMQ, so refusing a run under pressure is correct — in-process queueing is not.
"""

from __future__ import annotations

import dataclasses
import json
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Self

from docagent_shared.context import RequestContext
from docagent_shared.errors import (
    AuthorizationError,
    CorpusBlockedError,
    DocAgentError,
    StructureSelectionError,
    TenantIsolationError,
)
from docagent_shared.ports import ClockPort, LoggerPort
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .decision import (
    DecisionMaker,
    assert_plan_grants_nothing,
    assert_preserves_review,
    reconcile_plan,
)
from .errors import (
    LlmBudgetExceeded,
    LlmOutputTruncated,
    LlmProviderRefused,
    NodeFailed,
    PlanValidationError,
    RunAdmissionRejected,
    RunContractError,
    RunDeadlineExceeded,
    RunInputUnavailable,
    RunOutputRejected,
    RunStepLimitExceeded,
    RunToolCallLimitExceeded,
    WorkerConfigError,
)
from .graph import GraphEngine, RunAdmission, build_graph, resolve_engine
from .ports import (
    ConsumerPort,
    PortsFactory,
    QueueMessage,
    RunCallbackPort,
    RunInput,
    RunInputPort,
    RunLedgerPort,
    RunOutputPort,
    RunProgressPort,
)
from .projection import project_outputs
from .runs import AgentRunJob
from .state import RunLimits, RunStatus, SupervisorState

# Must equal the routing key the API publishes with. `services/api/app/jobs/routing.py:ROUTES`
# is the single source of truth and names JobKind.AGENT as
#   Route(exchange="docagent.agent.v1", routing_key="agent.run")
# and the broker topology (scripts/broker-topology.sh) declares a queue of that name bound to
# that exchange. The previous default, "docagent.agent.runs", is bound to no exchange at all: a worker
# started on it consumed an empty queue forever while jobs accumulated in the bound one, and
# nothing on either side logged an error. Changing one of these three names means changing all
# three.
DEFAULT_QUEUE = "agent.run"
DEFAULT_HEARTBEAT_PATH = "/scratch/healthz"

# The orchestrator's liveness probe reads the heartbeat file. Anything slower than this and a
# worker wedged inside one long run would still look healthy.
MAX_HEARTBEAT_INTERVAL_SECONDS = 30.0

# Transient infrastructure, not a verdict about the run: worth another delivery.
RETRYABLE_ERROR_CODES = frozenset(
    {
        RunInputUnavailable.code,
        NodeFailed.code,
        # Back-pressure, not a refusal of the work: the run is returned to the durable queue.
        RunAdmissionRejected.code,
    }
)

# A security or policy refusal, a malformed plan or an exhausted budget. Replaying any of these
# replays the same outcome, so the delivery goes to the DLQ for an operator to look at.
TERMINAL_ERRORS: tuple[type[DocAgentError], ...] = (
    AuthorizationError,
    TenantIsolationError,
    CorpusBlockedError,
    StructureSelectionError,
    PlanValidationError,
    RunStepLimitExceeded,
    RunDeadlineExceeded,
    RunToolCallLimitExceeded,
    LlmProviderRefused,
    LlmBudgetExceeded,
    LlmOutputTruncated,
    RunOutputRejected,
)

# Supervisor state -> the outcome vocabulary `PATCH /internal/v1/runs/{run_id}` accepts for a
# callback. The two vocabularies are deliberately different and were silently assumed identical:
# `RunStatus.COMPLETED` is "completed" and the callback wants "succeeded", so the report of every
# run that actually SUCCEEDED was rejected with a 422.
#
# The mapping is explicit rather than a `.replace()` or a shared enum because the overlap is
# partial in both directions. `pending` and `running` are deliberately ABSENT: they are states a
# run passes through, not outcomes, and `_report` refuses them instead of reporting a run as
# settled when it is not. `cancelled` and `timed_out` are in the callback's vocabulary and have
# no producer here yet -- a run that exceeds its deadline currently reports `failed` with
# `RunDeadlineExceeded.code`, which is accurate but coarser than the contract allows.
CALLBACK_STATUS: Mapping[RunStatus, str] = {
    RunStatus.COMPLETED: "succeeded",
    RunStatus.AWAITING_REVIEW: "awaiting_review",
    RunStatus.FAILED: "failed",
}


class ConsumerConfig(BaseModel):
    """Startup configuration. A budget outside the envelope is a refusal, never a warning."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    queue: str = DEFAULT_QUEUE
    prefetch: int = Field(default=1, ge=1)
    max_attempts: int = Field(default=3, ge=1)
    heartbeat_path: Path = Path(DEFAULT_HEARTBEAT_PATH)
    heartbeat_interval_seconds: float = Field(default=15.0, gt=0.0)
    poll_timeout_seconds: float = Field(default=5.0, gt=0.0)
    limits: RunLimits

    @model_validator(mode="after")
    def _budget_invariants(self) -> Self:
        if self.prefetch != 1:
            # Prefetch > 1 holds unacknowledged runs in this process while the graph's admission
            # gate refuses them, which turns back-pressure into silently redelivered work.
            raise WorkerConfigError("worker-agent consumes with prefetch 1", prefetch=self.prefetch)
        if self.heartbeat_interval_seconds > MAX_HEARTBEAT_INTERVAL_SECONDS:
            raise WorkerConfigError(
                "heartbeat interval exceeds the liveness budget",
                heartbeat_interval_seconds=self.heartbeat_interval_seconds,
            )
        return self

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        environ = os.environ if env is None else env

        def integer(name: str, default: int) -> int:
            raw = environ.get(name)
            if raw is None or not raw.strip():
                return default
            try:
                return int(raw)
            except ValueError:
                raise WorkerConfigError("not an integer", env_var=name) from None

        def number(name: str, default: float) -> float:
            raw = environ.get(name)
            if raw is None or not raw.strip():
                return default
            try:
                return float(raw)
            except ValueError:
                raise WorkerConfigError("not a number", env_var=name) from None

        try:
            limits = RunLimits.from_env(environ)
        except WorkerConfigError:
            raise
        except Exception:  # noqa: BLE001 - a bad limit is a startup refusal; the original
            # message would echo the offending environment value.
            raise WorkerConfigError("run limits rejected") from None

        try:
            return cls(
                queue=environ.get("AGENT_RUNS_QUEUE") or DEFAULT_QUEUE,
                prefetch=integer("RABBITMQ_PREFETCH", 1),
                max_attempts=integer("AGENT_MAX_ATTEMPTS", 3),
                heartbeat_path=Path(environ.get("WORKER_HEARTBEAT_PATH", DEFAULT_HEARTBEAT_PATH)),
                heartbeat_interval_seconds=number("WORKER_HEARTBEAT_INTERVAL_SECONDS", 15.0),
                poll_timeout_seconds=number("AGENT_POLL_TIMEOUT_SECONDS", 5.0),
                limits=limits,
            )
        except WorkerConfigError:
            raise
        except Exception:  # noqa: BLE001 - as above: never echo the rejected value.
            raise WorkerConfigError("worker configuration rejected") from None

    def log_fields(self) -> dict[str, object]:
        return {
            "queue": self.queue,
            "prefetch": self.prefetch,
            "max_attempts": self.max_attempts,
            "max_concurrent_runs": self.limits.max_concurrent_runs,
            "run_timeout_seconds": self.limits.run_timeout_s,
            "max_graph_steps": self.limits.max_graph_steps,
            "max_tool_calls": self.limits.max_tool_calls,
            "max_node_retries": self.limits.max_node_retries,
            "heartbeat_interval_seconds": self.heartbeat_interval_seconds,
        }


class Heartbeat:
    """Writes a small JSON liveness file atomically. Identifiers and counters only."""

    def __init__(
        self,
        path: Path,
        *,
        interval_seconds: float = 15.0,
        clock: ClockPort | None = None,
    ) -> None:
        if interval_seconds <= 0 or interval_seconds > MAX_HEARTBEAT_INTERVAL_SECONDS:
            raise WorkerConfigError(
                "heartbeat interval outside the liveness budget",
                heartbeat_interval_seconds=interval_seconds,
            )
        self.path = path
        self.interval_seconds = interval_seconds
        self._clock = clock
        self._last: datetime | None = None
        self._state = "starting"
        self._counters: dict[str, int] = {"runs_done": 0, "runs_failed": 0}
        self._lock = threading.Lock()

    @property
    def last_touch(self) -> datetime | None:
        return self._last

    def _now(self) -> datetime:
        if self._clock is None:
            # No ClockPort supplied: the heartbeat still has to be able to stamp a file.
            return datetime.now().astimezone()
        return self._clock.now()

    def set_state(self, state: str, **counters: int) -> None:
        with self._lock:
            self._state = state
            self._counters.update(counters)

    def due(self) -> bool:
        if self._last is None:
            return True
        return (self._now() - self._last).total_seconds() >= self.interval_seconds

    def touch(self, state: str | None = None, **counters: int) -> None:
        if state is not None or counters:
            self.set_state(state or self._state, **counters)
        now = self._now()
        with self._lock:
            payload = {
                "ts": now.isoformat(),
                "state": self._state,
                "pid": os.getpid(),
                "interval_seconds": self.interval_seconds,
                **self._counters,
            }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        temporary.replace(self.path)  # atomic: a probe never reads a half-written file
        self._last = now

    def maybe_touch(self, state: str | None = None, **counters: int) -> bool:
        if not self.due():
            if state is not None or counters:
                self.set_state(state or self._state, **counters)
            return False
        self.touch(state, **counters)
        return True


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """What the worker decided about one delivery, and what the broker should do with it."""

    status: RunStatus
    error_code: str | None
    requeue: bool
    duplicate: bool = False
    state: SupervisorState | None = None

    @property
    def failed(self) -> bool:
        return self.status is RunStatus.FAILED

    def log_fields(self) -> dict[str, object]:
        return {
            "status": self.status.value,
            "error_code": self.error_code,
            "requeue": self.requeue,
            "duplicate": self.duplicate,
        }


class AgentRunWorker:
    """Consumes one `agent.runs` delivery at a time.

    ack on a decided outcome, nack+requeue on a transient failure, nack without requeue (DLQ) on
    a contract breach or a policy refusal.
    """

    def __init__(
        self,
        config: ConsumerConfig,
        *,
        ports_factory: PortsFactory,
        run_input: RunInputPort,
        ledger: RunLedgerPort,
        logger: LoggerPort,
        clock: ClockPort | None = None,
        callback: RunCallbackPort | None = None,
        heartbeat: Heartbeat | None = None,
        engine: GraphEngine | None = None,
        outputs: RunOutputPort | None = None,
        progress: RunProgressPort | None = None,
    ) -> None:
        self.config = config
        self.logger = logger
        self._ports_factory = ports_factory
        self._run_input = run_input
        self._ledger = ledger
        self._callback = callback
        self._outputs = outputs
        self._progress = progress
        self._engine = engine
        self.heartbeat = heartbeat or Heartbeat(
            config.heartbeat_path,
            interval_seconds=config.heartbeat_interval_seconds,
            clock=clock,
        )
        # One admission gate for the whole worker, not one per run: a per-run gate would never
        # refuse anything, which is the opposite of what AGENT_MAX_CONCURRENT_RUNS is for.
        self._admission = RunAdmission(config.limits.max_concurrent_runs)
        self.runs_done = 0
        self.runs_failed = 0
        self._stop = threading.Event()

    def stop(self) -> None:
        """Ask the loop to finish the current delivery and return. Never kills a run mid-flight."""
        self._stop.set()

    # ------------------------------------------------------------------ one run

    def build_context(self, job: AgentRunJob, run_input: RunInput) -> RequestContext:
        """The run's scope. `acl_version` and the roles come from the stored command, not the bus.

        A message cannot name its own roles: that is the whole reason `agent.runs` carries a
        `plan_ref` and the API keeps the command.
        """
        identity = job.identity
        caller = identity.user_id or identity.service_id
        if caller is None:  # unreachable: RunIdentity requires exactly one of the two
            raise RunContractError("run message names no caller")
        return RequestContext(
            tenant_id=identity.tenant_id,
            user_id=caller,
            roles=run_input.roles,
            acl_version=run_input.acl_version,
            corpus_id=job.corpus_id,
            run_id=identity.run_id,
            correlation_id=identity.correlation_id,
        )

    def execute(self, job: AgentRunJob) -> RunOutcome:
        """Run one job whose `run_id` is already claimed. Raises; the caller classifies."""
        run_input = self._run_input.fetch(job.plan_ref, run_id=job.run_id, tenant_id=job.tenant_id)

        # A stored plan is untrusted until re-validated: it was written by another process and
        # may have been edited since. These two assertions are the reason it is safe to load one.
        assert_plan_grants_nothing()
        assert_preserves_review(run_input.plan, run_input.policy)

        ctx = self.build_context(job, run_input)
        # Gate on tenant content before anything is read. Retrieval re-checks the result after.
        ctx.requires_content_access()

        limits = job.budgets.narrow(self.config.limits)
        self.logger.info(
            "agent.run_admitted",
            **job.log_fields(),
            **run_input.log_fields(),
            **job.budgets.log_fields(),
            effective_run_timeout_s=limits.run_timeout_s,
            effective_max_graph_steps=limits.max_graph_steps,
            effective_max_tool_calls=limits.max_tool_calls,
        )

        ports = self._ports_factory(ctx, run_input)
        if self._progress is not None:
            ports = dataclasses.replace(ports, progress=self._narrator(job))
        # What the worker actually built, never what the stored command claims: the Decision
        # Maker routes to a claim-grounded workflow only when `extract_claims` is bound.
        policy = run_input.policy.model_copy(
            update={"llm_extraction_enabled": ports.extract_claims is not None}
        )
        # The Decision Maker runs here, and this is its only production call site. The rules are
        # the authority (ADR 0012): they derive the plan from the subject's classification and the
        # policy snapshot, and `reconcile_plan` lets the stored plan narrow that result but never
        # widen it, name another workflow or lower the review requirement. Fail-closed side
        # effect: `choose_workflow` raises CorpusBlockedError before any node runs when the
        # tenant has not enabled RAG for this corpus.
        subject = ports.analyse_subject(
            run_input.request.subject_text, language=run_input.request.language
        )
        derived = DecisionMaker(policy=policy, logger=self.logger).choose_workflow(subject, ctx=ctx)
        plan = reconcile_plan(run_input.plan, derived, policy)
        if plan.workflow is not run_input.plan.workflow:
            # Auditable, never silent: an operator must be able to see that the executed workflow
            # is not the one the stored command named, and which rule produced it.
            self.logger.warn(
                "agent.plan_superseded",
                **job.log_fields(),
                stored_workflow=run_input.plan.workflow.value,
                executed_workflow=plan.workflow.value,
                **plan.log_fields(),
            )

        state = SupervisorState(
            ctx=ctx,
            policy=policy,
            plan=plan,
            request=run_input.request,
            limits=limits,
            # Carried in so the state is complete from the start. The `analyse_subject` node still
            # runs: classification is deterministic, so it re-derives the same Subject, and
            # keeping the step in the sequence keeps the step cap and the trace honest.
            subject=subject,
        )
        graph = build_graph(
            ports=ports,
            limits=limits,
            engine=self._engine,
            admission=self._admission,
        )
        final = graph.invoke(state)
        return RunOutcome(status=final.status, error_code=None, requeue=False, state=final)

    # ------------------------------------------------------------- one delivery

    def handle_job(self, job: AgentRunJob, *, redelivered: bool = False) -> RunOutcome:
        """Claim, execute, classify, report.

        A *settled* run is written to the ledger, which makes a later redelivery a duplicate. A run
        that goes back to the durable queue keeps its claim open instead: the ledger's own lease
        expiry is what releases it, exactly as for a worker that crashed mid-run. This worker never
        releases a claim itself, and `RunLedgerPort` has no method to.
        """
        try:
            claimed = self._ledger.claim(job.run_id, tenant_id=job.tenant_id, attempt=job.attempt)
        except AuthorizationError as exc:
            # A verdict on this worker's rights, not an outage: a requeue replays the same refusal
            # at once. On 2026-12-08 an untrusted-peer refusal looped ~250 times a second here.
            # Dead-lettered for an operator; nothing ran and nothing is reported or settled.
            self.logger.error("agent.run_refused", **job.log_fields(), error_code=exc.code)
            self.runs_failed += 1
            return RunOutcome(status=RunStatus.FAILED, error_code=exc.code, requeue=False)
        except Exception:  # noqa: BLE001 - the ledger is the source of truth for idempotency;
            # without a claim this delivery cannot be executed safely, so it returns to the queue
            # as back-pressure rather than ending the consume loop with the delivery undecided.
            self.logger.error(
                "agent.ledger_unavailable", **job.log_fields(), error_code="ledger_unavailable"
            )
            return RunOutcome(
                status=RunStatus.FAILED, error_code="ledger_unavailable", requeue=True
            )

        if not claimed:
            # Already terminal: acknowledge the redelivery rather than produce a second report.
            self.logger.info("agent.run_duplicate_skipped", **job.log_fields())
            return RunOutcome(
                status=RunStatus.COMPLETED, error_code=None, requeue=False, duplicate=True
            )

        outcome = self._publish_outputs(job, self._execute_classified(job, redelivered=redelivered))

        # Only a settled run is finished. Writing a terminal row for a delivery that is about to be
        # requeued would make `claim()` refuse the redelivery, and the retry AGENT_MAX_ATTEMPTS
        # pays for would be acknowledged as a duplicate and silently dropped.
        if not outcome.requeue:
            try:
                self._ledger.finish(
                    job.run_id,
                    tenant_id=job.tenant_id,
                    status=outcome.status,
                    failure_code=outcome.error_code,
                )
            except Exception:  # noqa: BLE001 - if the ledger cannot be written the run must come
                # back, not be reported as settled.
                self.logger.error(
                    "agent.ledger_unavailable", **job.log_fields(), error_code="ledger_unavailable"
                )
                return RunOutcome(
                    status=RunStatus.FAILED, error_code="ledger_unavailable", requeue=True
                )

        self._report(job, outcome)
        if outcome.failed:
            self.runs_failed += 1
        else:
            self.runs_done += 1
        return outcome

    def _publish_outputs(self, job: AgentRunJob, outcome: RunOutcome) -> RunOutcome:
        """Hand the report, claims and findings to the API BEFORE the ledger settles the run.

        Order is the point: a run settled `awaiting_review` with no stored report would show a
        reviewer nothing to approve and could never be repaired by a redelivery, because the
        ledger would refuse it as a duplicate. So a transient failure here requeues the delivery
        with its claim still open, and a refusal fails the run with a code an operator can read.
        """
        if self._outputs is None or outcome.requeue or outcome.state is None:
            return outcome
        if outcome.status not in (RunStatus.COMPLETED, RunStatus.AWAITING_REVIEW):
            return outcome
        try:
            self._outputs.publish(
                job.run_id, tenant_id=job.tenant_id, outputs=project_outputs(outcome.state)
            )
        except (RunInputUnavailable, AuthorizationError) as exc:
            retry = isinstance(exc, RunInputUnavailable) and job.attempt < self.config.max_attempts
            self.logger.warn(
                "agent.outputs_unpublished",
                **job.log_fields(),
                error_code=exc.code,
                will_retry=retry,
            )
            return RunOutcome(status=RunStatus.FAILED, error_code=exc.code, requeue=retry)
        except (RunOutputRejected, RunContractError) as exc:
            self.logger.error("agent.outputs_rejected", **job.log_fields(), error_code=exc.code)
            return RunOutcome(
                status=RunStatus.FAILED, error_code=RunOutputRejected.code, requeue=False
            )
        self.logger.info(
            "agent.outputs_published",
            **job.log_fields(),
            section_count=len(outcome.state.report.sections) if outcome.state.report else 0,
            claim_count=len(outcome.state.claims),
            finding_count=len(outcome.state.findings),
        )
        return outcome

    def _execute_classified(self, job: AgentRunJob, *, redelivered: bool = False) -> RunOutcome:
        try:
            return self.execute(job)
        except TERMINAL_ERRORS as exc:
            # A verdict: never retried. Code only — an exception message can echo content.
            self.logger.error("agent.run_refused", **job.log_fields(), error_code=exc.code)
            return RunOutcome(status=RunStatus.FAILED, error_code=exc.code, requeue=False)
        except DocAgentError as exc:
            retry = (
                exc.code in RETRYABLE_ERROR_CODES
                and job.attempt < self.config.max_attempts
                and not _missing_on_redelivery(exc, redelivered=redelivered)
            )
            self.logger.warn(
                "agent.run_failed",
                **job.log_fields(),
                error_code=exc.code,
                will_retry=retry,
            )
            return RunOutcome(status=RunStatus.FAILED, error_code=exc.code, requeue=retry)
        except Exception as exc:  # noqa: BLE001 - last line of defence for one delivery.
            # The class name only, never the message, which may quote a question or a passage.
            self.logger.error(
                "agent.run_failed",
                **job.log_fields(),
                error_code="unhandled_worker_error",
                error_class=type(exc).__name__,
            )
            return RunOutcome(
                status=RunStatus.FAILED, error_code="unhandled_worker_error", requeue=False
            )

    def _narrator(self, job: AgentRunJob) -> Callable[[str, str, str | None], None]:
        """Bind the progress port to this run's identity, the same projection `_report` sends."""
        port = self._progress
        identity = job.identity.log_fields()

        def narrate(event: str, step_id: str, error_code: str | None) -> None:
            if port is not None:
                port.node(identity, event=event, step_id=step_id, error_code=error_code)

        return narrate

    def _report(self, job: AgentRunJob, outcome: RunOutcome) -> None:
        if self._callback is None:
            return
        reported = CALLBACK_STATUS.get(outcome.status)
        if reported is None:
            # `pending` and `running` are supervisor states, not outcomes. Reporting one as an
            # outcome would tell the stream a run had settled when it had not, so the report is
            # refused rather than invented. The ledger still holds the truth either way.
            self.logger.error(
                "agent.callback_refused",
                **job.identity.log_fields(),
                error_code="callback_status_not_terminal",
            )
            return
        payload: dict[str, object] = {
            # `identity.log_fields()`, NOT `job.log_fields()`. The job projection also carries
            # `corpus_id`, `plan_ref`, `attempt` and `document_count`, which `RunCallback`
            # forbids -- so using it 422'd every callback this worker ever sent. A log projection
            # and a wire contract are different things that happened to share a method name.
            **job.identity.log_fields(),
            "status": reported,
            "error_code": outcome.error_code,
        }
        if outcome.state is not None:
            final = outcome.state
            # Identifiers and counts. The report body, the citations' text and the subject
            # question stay where they are; the API reads them from its own stores.
            payload |= {
                "review_reason_key": final.review_reason_key,
                "steps_used": final.steps_used,
                "tool_calls_used": final.tool_calls_used,
                "section_count": len(final.report.sections) if final.report else 0,
            }
        try:
            self._callback.report(payload)
        except Exception:  # noqa: BLE001 - an unreachable API must not lose the outcome;
            # the ledger already holds it, so the code is logged and the outcome stands.
            self.logger.error(
                "agent.callback_failed", **job.log_fields(), error_code="callback_unavailable"
            )

    def handle_message(self, message: QueueMessage) -> RunOutcome:
        """Parse and run one delivery. A contract breach is never requeued: replaying a
        malformed message only replays the bug."""
        try:
            job = AgentRunJob.from_bytes(message.body)
        except RunContractError as exc:
            self.logger.error(
                "agent.run_rejected",
                error_code=exc.code,
                queue=self.config.queue,
                redelivered=message.redelivered,
                **exc.details,
            )
            self.runs_failed += 1
            return RunOutcome(status=RunStatus.FAILED, error_code=exc.code, requeue=False)
        return self.handle_job(job, redelivered=message.redelivered)

    # ------------------------------------------------------------------ the loop

    def run(
        self,
        consumer: ConsumerPort,
        *,
        max_messages: int | None = None,
        side: Callable[[float], bool] | None = None,
    ) -> int:
        """Serial consume loop. Returns the number of `agent.run` deliveries handled.

        `side` is one poll of a second queue in this same process (`assistant.reply`, ADR 0023):
        it runs after every poll of this one, so the two strictly alternate and neither starves
        the other. Each poll then waits half the timeout, keeping a SIGTERM's latency unchanged.
        A side poll that raises is logged and the loop continues: a chat fault never stops runs.
        """
        handled = 0
        timeout = self.config.poll_timeout_seconds
        if side is not None:
            timeout = max(0.5, timeout / 2)
        self.heartbeat.touch("idle", runs_done=self.runs_done, runs_failed=self.runs_failed)
        while not self._stop.is_set():
            if max_messages is not None and handled >= max_messages:
                break
            message = consumer.next_message(timeout_seconds=timeout)
            if message is None:
                self.heartbeat.maybe_touch(
                    "idle", runs_done=self.runs_done, runs_failed=self.runs_failed
                )
                side_handled = self._poll_side(side, timeout)
                if max_messages is not None and not side_handled:
                    break
                continue
            self.heartbeat.touch("processing", runs_done=self.runs_done)
            outcome = self.handle_message(message)
            handled += 1
            if outcome.requeue:
                consumer.nack(message.delivery_tag, requeue=True)
            elif outcome.failed:
                consumer.nack(message.delivery_tag, requeue=False)  # -> agent.runs.dlq
            else:
                consumer.ack(message.delivery_tag)
            self.heartbeat.touch("idle", runs_done=self.runs_done, runs_failed=self.runs_failed)
            self._poll_side(side, timeout)
        return handled

    def _poll_side(self, side: Callable[[float], bool] | None, timeout: float) -> bool:
        if side is None or self._stop.is_set():
            return False
        # Touched BEFORE the poll too: a chat reply holds this thread for up to ~90 s (two 45 s
        # provider attempts), and the liveness check fails a heartbeat older than 120 s.
        self.heartbeat.touch("idle", runs_done=self.runs_done, runs_failed=self.runs_failed)
        try:
            handled = side(timeout)
        except Exception as exc:  # noqa: BLE001 - the side queue must never end the run loop.
            self.logger.error(
                "worker.side_poll_failed",
                error_code="side_poll_failed",
                error_class=type(exc).__name__,
            )
            return False
        if handled:
            self.heartbeat.touch("idle", runs_done=self.runs_done, runs_failed=self.runs_failed)
        return handled


def _missing_on_redelivery(exc: DocAgentError, *, redelivered: bool) -> bool:
    """A 404 from the internal API on a delivery the broker has already handed out once.

    The first 404 stays retryable: publishing a run and committing its stored command are not one
    atomic act, so a delivery can outrun the insert. A second one is not that race. `attempt` comes
    from the message body and a requeue never increments it, so `attempt < max_attempts` alone
    never ends the retries: on 2026-12-08 one run whose command did not exist was requeued at the
    head of `agent.run` several times a second and every run behind it stayed `accepted`.
    """
    return redelivered and exc.details.get("status") == 404


def describe_startup(config: ConsumerConfig) -> dict[str, object]:
    """Startup fields for the entry point: configuration only, nothing tenant-scoped."""
    return config.log_fields() | {"engine": resolve_engine().value}


__all__ = [
    "DEFAULT_HEARTBEAT_PATH",
    "DEFAULT_QUEUE",
    "MAX_HEARTBEAT_INTERVAL_SECONDS",
    "RETRYABLE_ERROR_CODES",
    "TERMINAL_ERRORS",
    "AgentRunWorker",
    "ConsumerConfig",
    "Heartbeat",
    "RunOutcome",
    "describe_startup",
]

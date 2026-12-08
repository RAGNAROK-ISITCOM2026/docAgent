"""The `agent.runs` consumer: idempotent on `run_id`, bounded, and never a second report.

Four properties carry this file, in order of what they protect:

1. **Idempotency.** A redelivery whose `run_id` the ledger refuses to claim is *acknowledged*, not
   executed: no second fetch, no second graph run, no second report. Delete the claim guard and a
   duplicate silently produces a second report for the same run.
2. **Retryable versus terminal.** A verdict (authorization, isolation, corpus, plan, budget) and a
   contract breach are never requeued — replaying them replays the same outcome or the same bug.
   Only transient infrastructure comes back, and only while attempts remain.
3. **Budgets narrow at consume time.** A message may tighten the envelope and never widen it. The
   assertion is behavioural: a tight message budget must actually end the run, and a greedy one
   must change nothing.
4. **No personal data in a log or a callback.** Every error is raised carrying a sentinel *as its
   message*, and the assertion is that the sentinel never appears in any logged field — because the
   code logs `exc.code` and `type(exc).__name__`, never `str(exc)`.

Everything is a pure-Python fake: no broker, no HTTP, no database, no sleep. The graph itself runs
for real, over the conftest fakes, so the budget assertions are end-to-end rather than mocked.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import (
    AuthorizationError,
    CorpusBlockedError,
    DocAgentError,
    StructureSelectionError,
    TenantIsolationError,
)
from docagent_shared.evidence import Sensitivity

from orchestrator.consumer import (
    CALLBACK_STATUS,
    DEFAULT_HEARTBEAT_PATH,
    DEFAULT_QUEUE,
    MAX_HEARTBEAT_INTERVAL_SECONDS,
    RETRYABLE_ERROR_CODES,
    TERMINAL_ERRORS,
    AgentRunWorker,
    ConsumerConfig,
    Heartbeat,
    RunOutcome,
    describe_startup,
)
from orchestrator.decision import CANONICAL_STEPS, PolicySnapshot, WorkflowName, WorkflowPlan
from orchestrator.errors import (
    GraphEngineUnavailable,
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
from orchestrator.graph import GraphEngine
from orchestrator.nodes import Ports
from orchestrator.ports import QueueMessage, RunInput
from orchestrator.runs import FORBIDDEN_FIELDS, AgentRunJob
from orchestrator.state import ReportRequest, RunLimits, RunStatus, SupervisorState

from .conftest import PERSONAL_DATA_SENTINELS, SUBJECT_SENTINEL, RecordingLogger

IDENTITY: dict[str, object] = {
    "tenant_id": "tenant-a",
    "correlation_id": "cid-0123456789ab",
    "run_id": "run-1",
    "user_id": "user-1",
    "job_id": "job-1",
}
BUDGETS: dict[str, object] = {
    "max_tool_calls": 25,
    "max_graph_steps": 20,
    "run_timeout_seconds": 300,
}


def _payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "identity": dict(IDENTITY),
        "plan_ref": "plan/abc123",
        "corpus_id": "corpus-1",
        "budgets": dict(BUDGETS),
        "attempt": 1,
        "document_ids": ["doc-1"],
    }
    base.update(overrides)
    return base


def _message(
    *, delivery_tag: str = "dt-1", redelivered: bool = False, **overrides: object
) -> QueueMessage:
    return QueueMessage(
        delivery_tag=delivery_tag,
        body=json.dumps(_payload(**overrides)).encode("utf-8"),
        redelivered=redelivered,
    )


def _job(**overrides: object) -> AgentRunJob:
    return AgentRunJob.from_payload(_payload(**overrides))


# --------------------------------------------------------------------- the fakes


class FakeConsumer:
    """ConsumerPort fake. Records the broker decisions; never blocks."""

    def __init__(self, messages: list[QueueMessage] | None = None) -> None:
        self.pending = list(messages or [])
        self.acked: list[str] = []
        self.nacked: list[tuple[str, bool]] = []
        self.poll_timeouts: list[float] = []

    def next_message(self, *, timeout_seconds: float) -> QueueMessage | None:
        self.poll_timeouts.append(timeout_seconds)
        return self.pending.pop(0) if self.pending else None

    def ack(self, delivery_tag: str) -> None:
        self.acked.append(delivery_tag)

    def nack(self, delivery_tag: str, *, requeue: bool) -> None:
        self.nacked.append((delivery_tag, requeue))

    @property
    def decisions(self) -> list[tuple[str, str]]:
        return [("ack", tag) for tag in self.acked] + [
            ("requeue" if requeue else "dlq", tag) for tag, requeue in self.nacked
        ]


class FakeLedger:
    """RunLedgerPort fake. `finish` marks the run terminal, which is what makes a redelivery a
    duplicate — exactly the contract `claim`'s docstring states."""

    def __init__(
        self,
        *,
        terminal: set[str] | None = None,
        claim_error: Exception | None = None,
        finish_error: Exception | None = None,
        terminal_on_finish: bool = True,
    ) -> None:
        self.terminal = set(terminal or ())
        self.claims: list[tuple[str, str, int]] = []
        self.finishes: list[tuple[str, str, RunStatus, str | None]] = []
        self._claim_error = claim_error
        self._finish_error = finish_error
        self._terminal_on_finish = terminal_on_finish
        self.on_finish: object = None

    def claim(self, run_id: str, *, tenant_id: str, attempt: int) -> bool:
        self.claims.append((run_id, tenant_id, attempt))
        if self._claim_error is not None:
            raise self._claim_error
        return run_id not in self.terminal

    def finish(
        self, run_id: str, *, tenant_id: str, status: RunStatus, failure_code: str | None
    ) -> None:
        self.finishes.append((run_id, tenant_id, status, failure_code))
        if self._finish_error is not None:
            raise self._finish_error
        if self._terminal_on_finish:
            self.terminal.add(run_id)
        if callable(self.on_finish):
            self.on_finish()


class FakeRunInputPort:
    """RunInputPort fake over the stored run command behind `plan_ref`."""

    def __init__(self, stored: RunInput, *, error: Exception | None = None) -> None:
        self._stored = stored
        self._error = error
        self.calls: list[tuple[str, str, str]] = []

    def fetch(self, plan_ref: str, *, run_id: str, tenant_id: str) -> RunInput:
        self.calls.append((plan_ref, run_id, tenant_id))
        if self._error is not None:
            raise self._error
        return self._stored


class FakeCallback:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.payloads: list[dict[str, object]] = []
        self._error = error

    def report(self, payload: Mapping[str, object]) -> None:
        self.payloads.append(dict(payload))
        if self._error is not None:
            raise self._error


class MovableClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def now(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment += timedelta(seconds=seconds)


@dataclass
class Harness:
    worker: AgentRunWorker
    config: ConsumerConfig
    logger: RecordingLogger
    ledger: FakeLedger
    run_input: FakeRunInputPort
    callback: FakeCallback | None
    stored: RunInput
    heartbeat_path: Path
    factory_calls: list[tuple[RequestContext, RunInput]] = field(default_factory=list)

    def events(self) -> list[tuple[str, str]]:
        return [(level, event) for level, event, _ in self.logger.calls]

    def fields_of(self, event: str) -> dict[str, object]:
        for _, name, fields in self.logger.calls:
            if name == event:
                return fields
        raise AssertionError(f"no {event} log line in {self.events()}")


@pytest.fixture
def stored_command(policy: PolicySnapshot, plan: WorkflowPlan) -> RunInput:
    return RunInput(
        request=ReportRequest(subject_text=SUBJECT_SENTINEL, language="fr", top_k=5),
        policy=policy,
        plan=plan,
        roles=frozenset({Role.READER}),
        acl_version="acl-7",
    )


# The fixture returns its builder; tests call it with the keyword overrides they need.
MakeHarness = Callable[..., Harness]


@pytest.fixture
def make_harness(  # one builder keeps every test free of wiring noise
    tmp_path: Path,
    logger: RecordingLogger,
    ports: Ports,
    limits: RunLimits,
    stored_command: RunInput,
) -> MakeHarness:
    def build(
        *,
        stored: RunInput | None = None,
        fetch_error: Exception | None = None,
        ledger: FakeLedger | None = None,
        with_callback: bool = True,
        callback_error: Exception | None = None,
        run_limits: RunLimits | None = None,
        max_attempts: int = 3,
        ports_override: Ports | None = None,
    ) -> Harness:
        config = ConsumerConfig(
            heartbeat_path=tmp_path / "healthz",
            max_attempts=max_attempts,
            limits=run_limits or limits,
        )
        command = stored if stored is not None else stored_command
        run_input_port = FakeRunInputPort(command, error=fetch_error)
        the_ledger = ledger if ledger is not None else FakeLedger()
        callback = FakeCallback(error=callback_error) if with_callback else None
        factory_calls: list[tuple[RequestContext, RunInput]] = []

        def factory(ctx: RequestContext, run_input: RunInput) -> Ports:
            factory_calls.append((ctx, run_input))
            return ports_override or ports

        worker = AgentRunWorker(
            config,
            ports_factory=factory,
            run_input=run_input_port,
            ledger=the_ledger,
            logger=logger,
            callback=callback,
        )
        return Harness(
            worker=worker,
            config=config,
            logger=logger,
            ledger=the_ledger,
            run_input=run_input_port,
            callback=callback,
            stored=command,
            heartbeat_path=config.heartbeat_path,
            factory_calls=factory_calls,
        )

    return build


def _assert_no_personal_data(logger: RecordingLogger) -> None:
    rendered = logger.rendered()
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered
    for _, _, fields in logger.calls:
        assert not FORBIDDEN_FIELDS.intersection(fields)


# ================================================================ ConsumerConfig


def test_the_default_configuration_is_the_vps_envelope(limits: RunLimits) -> None:
    config = ConsumerConfig(limits=limits)
    assert config.queue == DEFAULT_QUEUE
    assert config.prefetch == 1
    assert config.max_attempts == 3
    assert config.heartbeat_path == Path(DEFAULT_HEARTBEAT_PATH)
    assert config.heartbeat_interval_seconds <= MAX_HEARTBEAT_INTERVAL_SECONDS


def test_a_prefetch_above_one_is_refused(limits: RunLimits) -> None:
    # Prefetch > 1 holds unacknowledged runs here while the admission gate refuses them, which
    # turns back-pressure into silently redelivered work.
    with pytest.raises(WorkerConfigError) as caught:
        ConsumerConfig(limits=limits, prefetch=2)
    assert caught.value.details == {"prefetch": 2}


def test_a_heartbeat_interval_beyond_the_liveness_budget_is_refused(limits: RunLimits) -> None:
    with pytest.raises(WorkerConfigError):
        ConsumerConfig(limits=limits, heartbeat_interval_seconds=MAX_HEARTBEAT_INTERVAL_SECONDS + 1)


def test_the_configuration_is_frozen_and_closed(limits: RunLimits) -> None:
    config = ConsumerConfig(limits=limits)
    with pytest.raises(Exception):  # noqa: B017 - pydantic frozen refusal
        config.queue = "other"
    with pytest.raises(Exception):  # noqa: B017 - extra="forbid"
        ConsumerConfig(limits=limits, surprise=1)  # type: ignore[call-arg]


def test_from_env_reads_the_queue_the_attempts_and_the_limits() -> None:
    config = ConsumerConfig.from_env(
        {
            "AGENT_RUNS_QUEUE": "docagent.agent.runs.canary",
            "AGENT_MAX_ATTEMPTS": "5",
            "WORKER_HEARTBEAT_PATH": "/scratch/hb",
            "WORKER_HEARTBEAT_INTERVAL_SECONDS": "10",
            "AGENT_POLL_TIMEOUT_SECONDS": "2.5",
            "AGENT_MAX_GRAPH_STEPS": "9",
        }
    )
    assert config.queue == "docagent.agent.runs.canary"
    assert config.max_attempts == 5
    assert config.heartbeat_path == Path("/scratch/hb")
    assert config.heartbeat_interval_seconds == 10.0
    assert config.poll_timeout_seconds == 2.5
    assert config.limits.max_graph_steps == 9


def test_from_env_treats_a_blank_value_as_absent() -> None:
    config = ConsumerConfig.from_env({"AGENT_MAX_ATTEMPTS": "   ", "AGENT_RUNS_QUEUE": ""})
    assert config.max_attempts == 3
    assert config.queue == DEFAULT_QUEUE


def test_from_env_refuses_a_non_integer_naming_the_variable_only() -> None:
    with pytest.raises(WorkerConfigError) as caught:
        ConsumerConfig.from_env({"AGENT_MAX_ATTEMPTS": SUBJECT_SENTINEL})
    assert caught.value.details == {"env_var": "AGENT_MAX_ATTEMPTS"}
    assert SUBJECT_SENTINEL not in f"{caught.value} {caught.value.details}"


def test_from_env_refuses_a_non_number_naming_the_variable_only() -> None:
    with pytest.raises(WorkerConfigError) as caught:
        ConsumerConfig.from_env({"AGENT_POLL_TIMEOUT_SECONDS": SUBJECT_SENTINEL})
    assert caught.value.details == {"env_var": "AGENT_POLL_TIMEOUT_SECONDS"}
    assert SUBJECT_SENTINEL not in f"{caught.value} {caught.value.details}"


def test_from_env_refuses_a_prefetch_above_one() -> None:
    with pytest.raises(WorkerConfigError):
        ConsumerConfig.from_env({"RABBITMQ_PREFETCH": "16"})


def test_from_env_refuses_a_bad_limit_without_echoing_the_value() -> None:
    # A bad budget is a startup refusal, never a warning, and the rejected value never surfaces.
    for env in (
        {"AGENT_MAX_TOOL_CALLS": SUBJECT_SENTINEL},
        {"AGENT_MAX_GRAPH_STEPS": "0"},
        {"AGENT_RUN_TIMEOUT_SECONDS": "-5"},
    ):
        with pytest.raises(WorkerConfigError) as caught:
            ConsumerConfig.from_env(env)
        assert SUBJECT_SENTINEL not in f"{caught.value} {caught.value.details}"


def test_from_env_refuses_a_zero_heartbeat_interval() -> None:
    with pytest.raises(WorkerConfigError):
        ConsumerConfig.from_env({"WORKER_HEARTBEAT_INTERVAL_SECONDS": "0"})


def test_configuration_log_fields_are_configuration_only(limits: RunLimits) -> None:
    fields = ConsumerConfig(limits=limits).log_fields()
    assert set(fields) == {
        "queue",
        "prefetch",
        "max_attempts",
        "max_concurrent_runs",
        "run_timeout_seconds",
        "max_graph_steps",
        "max_tool_calls",
        "max_node_retries",
        "heartbeat_interval_seconds",
    }
    # Nothing tenant-scoped belongs in a startup line.
    assert not {"tenant_id", "run_id", "user_id", "heartbeat_path"}.intersection(fields)


def test_describe_startup_adds_the_resolved_engine(
    limits: RunLimits, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DOCAGENT_GRAPH_ENGINE", raising=False)
    config = ConsumerConfig(limits=limits)
    out = describe_startup(config)
    assert out["engine"] == GraphEngine.SEQUENTIAL.value
    assert set(out) == set(config.log_fields()) | {"engine"}


# ===================================================================== Heartbeat


@pytest.mark.parametrize("interval", [0.0, -1.0, MAX_HEARTBEAT_INTERVAL_SECONDS + 0.1])
def test_a_heartbeat_outside_the_liveness_budget_is_refused(
    tmp_path: Path, interval: float
) -> None:
    with pytest.raises(WorkerConfigError):
        Heartbeat(tmp_path / "hb", interval_seconds=interval)


def test_the_first_touch_is_always_due(tmp_path: Path) -> None:
    beat = Heartbeat(tmp_path / "hb", clock=MovableClock(datetime(2026, 12, 3, 10, 0)))
    assert beat.last_touch is None
    assert beat.due() is True


def test_a_touch_writes_identifiers_and_counters_only(tmp_path: Path) -> None:
    clock = MovableClock(datetime(2026, 12, 3, 10, 0))
    beat = Heartbeat(tmp_path / "nested" / "hb", interval_seconds=15.0, clock=clock)
    beat.touch("processing", runs_done=2, runs_failed=1)
    payload = json.loads((tmp_path / "nested" / "hb").read_text(encoding="utf-8"))
    assert set(payload) == {"ts", "state", "pid", "interval_seconds", "runs_done", "runs_failed"}
    assert payload["state"] == "processing"
    assert payload["runs_done"] == 2
    assert beat.last_touch == clock.now()


def test_a_touch_leaves_no_temporary_file_behind(tmp_path: Path) -> None:
    beat = Heartbeat(tmp_path / "hb", clock=MovableClock(datetime(2026, 12, 3, 10, 0)))
    beat.touch("idle")
    assert [p.name for p in sorted(tmp_path.iterdir())] == ["hb"]


def test_the_heartbeat_payload_can_carry_no_free_text(tmp_path: Path) -> None:
    beat = Heartbeat(tmp_path / "hb", clock=MovableClock(datetime(2026, 12, 3, 10, 0)))
    beat.touch("idle", runs_done=1)
    rendered = (tmp_path / "hb").read_text(encoding="utf-8")
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered


def test_a_heartbeat_is_not_due_again_before_its_interval(tmp_path: Path) -> None:
    clock = MovableClock(datetime(2026, 12, 3, 10, 0))
    beat = Heartbeat(tmp_path / "hb", interval_seconds=15.0, clock=clock)
    beat.touch("idle")
    clock.advance(14.0)
    assert beat.due() is False
    clock.advance(1.0)
    assert beat.due() is True


def test_maybe_touch_records_the_counters_even_when_it_does_not_write(tmp_path: Path) -> None:
    clock = MovableClock(datetime(2026, 12, 3, 10, 0))
    path = tmp_path / "hb"
    beat = Heartbeat(path, interval_seconds=15.0, clock=clock)
    beat.touch("idle", runs_done=0)
    assert beat.maybe_touch("processing", runs_done=7) is False
    assert json.loads(path.read_text())["runs_done"] == 0  # not written yet
    clock.advance(15.0)
    assert beat.maybe_touch() is True
    written = json.loads(path.read_text())
    assert (written["state"], written["runs_done"]) == ("processing", 7)


# ===================================================================== RunOutcome


def test_only_a_failed_status_counts_as_failed(state: SupervisorState) -> None:
    for status in (RunStatus.COMPLETED, RunStatus.AWAITING_REVIEW):
        assert not RunOutcome(status=status, error_code=None, requeue=False).failed
    assert RunOutcome(status=RunStatus.FAILED, error_code="x", requeue=False).failed


def test_outcome_log_fields_are_the_four_decision_fields(state: SupervisorState) -> None:
    outcome = RunOutcome(status=RunStatus.COMPLETED, error_code=None, requeue=False, state=state)
    fields = outcome.log_fields()
    assert set(fields) == {"status", "error_code", "requeue", "duplicate"}
    # The state is carried in the object for the callback, never in the log projection.
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in repr(fields)


# ====================================================== a contract breach: no claim


def test_a_malformed_delivery_is_refused_before_anything_is_claimed(
    make_harness: MakeHarness,
) -> None:
    harness = make_harness()
    outcome = harness.worker.handle_message(QueueMessage(delivery_tag="dt-1", body=b"{"))
    assert outcome.failed and outcome.requeue is False
    assert outcome.error_code == RunContractError.code
    assert harness.ledger.claims == []  # parse first: a broken message never reaches the ledger
    assert harness.run_input.calls == []
    assert harness.factory_calls == []
    assert harness.worker.runs_failed == 1


def test_a_delivery_carrying_document_content_is_refused_and_never_echoed(
    make_harness: MakeHarness,
) -> None:
    harness = make_harness()
    outcome = harness.worker.handle_message(
        QueueMessage(
            delivery_tag="dt-1",
            body=json.dumps(_payload(question=SUBJECT_SENTINEL)).encode("utf-8"),
            redelivered=True,
        )
    )
    assert outcome.error_code == RunContractError.code
    assert outcome.requeue is False
    fields = harness.fields_of("agent.run_rejected")
    assert fields["forbidden_fields"] == ["question"]
    assert fields["redelivered"] is True
    _assert_no_personal_data(harness.logger)


def test_the_loop_sends_a_contract_breach_to_the_dlq(make_harness: MakeHarness) -> None:
    harness = make_harness()
    consumer = FakeConsumer([QueueMessage(delivery_tag="dt-1", body=b"not json")])
    assert harness.worker.run(consumer, max_messages=1) == 1
    assert consumer.decisions == [("dlq", "dt-1")]


# ================================================= 1. idempotency on the run_id


def test_a_claim_refusal_acknowledges_the_redelivery_without_running_it(
    make_harness: MakeHarness,
) -> None:
    harness = make_harness(ledger=FakeLedger(terminal={"run-1"}))
    outcome = harness.worker.handle_message(_message(redelivered=True))

    assert outcome.duplicate is True
    assert outcome.status is RunStatus.COMPLETED  # ack, not DLQ
    assert outcome.requeue is False
    assert not outcome.failed
    # Nothing at all was executed for the duplicate.
    assert harness.run_input.calls == []
    assert harness.factory_calls == []
    assert harness.ledger.finishes == []
    assert harness.callback is not None and harness.callback.payloads == []
    assert ("info", "agent.run_duplicate_skipped") in harness.events()


def test_a_redelivery_of_a_finished_run_produces_exactly_one_report(
    make_harness: MakeHarness,
) -> None:
    # The correctness heart of the consumer: the same body twice, one run, one report, two acks.
    harness = make_harness()
    consumer = FakeConsumer([_message(delivery_tag="dt-1"), _message(delivery_tag="dt-2")])
    assert harness.worker.run(consumer, max_messages=2) == 2

    assert len(harness.run_input.calls) == 1
    assert len(harness.factory_calls) == 1
    assert harness.callback is not None and len(harness.callback.payloads) == 1
    assert len(harness.ledger.finishes) == 1
    assert [run_id for run_id, _, _ in harness.ledger.claims] == ["run-1", "run-1"]
    assert consumer.decisions == [("ack", "dt-1"), ("ack", "dt-2")]


def test_the_claim_is_scoped_to_the_tenant_and_names_the_attempt(make_harness: MakeHarness) -> None:
    harness = make_harness()
    harness.worker.handle_message(_message(attempt=2))
    assert harness.ledger.claims == [("run-1", "tenant-a", 2)]


def test_two_distinct_runs_are_each_claimed_and_each_executed(make_harness: MakeHarness) -> None:
    harness = make_harness()
    second = {**IDENTITY, "run_id": "run-2"}
    consumer = FakeConsumer(
        [_message(delivery_tag="dt-1"), _message(delivery_tag="dt-2", identity=second)]
    )
    assert harness.worker.run(consumer, max_messages=2) == 2
    assert [run_id for run_id, _, _ in harness.ledger.claims] == ["run-1", "run-2"]
    assert len(harness.run_input.calls) == 2
    assert harness.worker.runs_done == 2


def test_a_ledger_outage_on_claim_is_back_pressure_not_a_dead_loop(
    make_harness: MakeHarness,
) -> None:
    # Without a claim the delivery cannot be executed safely, so it returns to the durable queue.
    # The outage must not end the consume loop with the delivery undecided.
    harness = make_harness(ledger=FakeLedger(claim_error=RuntimeError(SUBJECT_SENTINEL)))
    consumer = FakeConsumer([_message()])
    assert harness.worker.run(consumer, max_messages=1) == 1
    assert consumer.decisions == [("requeue", "dt-1")]
    assert harness.run_input.calls == []  # nothing ran without a claim
    assert harness.fields_of("agent.ledger_unavailable")["error_code"] == "ledger_unavailable"
    _assert_no_personal_data(harness.logger)


def test_a_refused_claim_dead_letters_instead_of_requeueing(make_harness: MakeHarness) -> None:
    # Regression: the API refusing this worker (untrusted peer) was requeued like an outage, and
    # the same refusal replayed ~250 times a second. A verdict goes to the DLQ, once.
    harness = make_harness(ledger=FakeLedger(claim_error=AuthorizationError(SUBJECT_SENTINEL)))
    consumer = FakeConsumer([_message()])
    assert harness.worker.run(consumer, max_messages=1) == 1
    assert consumer.decisions == [("dlq", "dt-1")]
    assert harness.run_input.calls == []  # nothing ran without a claim
    assert harness.ledger.finishes == []  # no claim, so nothing to settle
    assert harness.fields_of("agent.run_refused")["error_code"] == AuthorizationError.code
    _assert_no_personal_data(harness.logger)


# =========================================== 2. retryable versus terminal errors

TERMINAL_CASES = [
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
]


@pytest.mark.parametrize("error_class", TERMINAL_CASES)
def test_a_verdict_is_never_requeued(
    make_harness: MakeHarness, error_class: type[DocAgentError]
) -> None:
    # The message is the sentinel: a verdict is logged by code, never by message.
    harness = make_harness(fetch_error=error_class(SUBJECT_SENTINEL))
    outcome = harness.worker.handle_message(_message(attempt=1))

    assert outcome.requeue is False
    assert outcome.failed
    assert outcome.error_code == error_class.code
    assert ("error", "agent.run_refused") in harness.events()
    _assert_no_personal_data(harness.logger)


def test_every_terminal_error_class_is_in_the_declared_tuple() -> None:
    assert set(TERMINAL_CASES) == set(TERMINAL_ERRORS)


def test_no_terminal_error_code_is_also_marked_retryable() -> None:
    assert {error.code for error in TERMINAL_ERRORS}.isdisjoint(RETRYABLE_ERROR_CODES)


def test_the_retryable_set_is_exactly_transient_infrastructure() -> None:
    assert RETRYABLE_ERROR_CODES == {
        RunInputUnavailable.code,
        NodeFailed.code,
        RunAdmissionRejected.code,
    }


@pytest.mark.parametrize("error_class", [RunInputUnavailable, NodeFailed, RunAdmissionRejected])
def test_a_transient_failure_is_requeued_while_attempts_remain(
    make_harness: MakeHarness, error_class: type[DocAgentError]
) -> None:
    harness = make_harness(fetch_error=error_class(SUBJECT_SENTINEL), max_attempts=3)
    outcome = harness.worker.handle_message(_message(attempt=1))

    assert outcome.requeue is True
    assert outcome.error_code == error_class.code
    assert harness.fields_of("agent.run_failed")["will_retry"] is True
    _assert_no_personal_data(harness.logger)


@pytest.mark.parametrize("error_class", [RunInputUnavailable, NodeFailed, RunAdmissionRejected])
def test_a_transient_failure_stops_being_requeued_at_the_attempt_cap(
    make_harness: MakeHarness, error_class: type[DocAgentError]
) -> None:
    harness = make_harness(fetch_error=error_class("transient"), max_attempts=3)
    outcome = harness.worker.handle_message(_message(attempt=3))
    assert outcome.requeue is False
    assert harness.fields_of("agent.run_failed")["will_retry"] is False


def test_a_missing_command_on_a_redelivery_settles_instead_of_looping(
    make_harness: MakeHarness,
) -> None:
    # 2026-12-08: a run with no stored command 404'd, was requeued as attempt 1 forever, and every
    # run queued behind it stayed `accepted`. The redelivered 404 must end the retries.
    harness = make_harness(
        fetch_error=RunInputUnavailable("internal_api_unavailable", status=404), max_attempts=3
    )
    outcome = harness.worker.handle_message(_message(attempt=1, redelivered=True))
    assert outcome.requeue is False
    assert outcome.error_code == RunInputUnavailable.code
    assert harness.fields_of("agent.run_failed")["will_retry"] is False


def test_a_missing_command_on_the_first_delivery_is_still_retried(
    make_harness: MakeHarness,
) -> None:
    # The publish can outrun the command insert, so the first 404 is that race, not a verdict.
    harness = make_harness(
        fetch_error=RunInputUnavailable("internal_api_unavailable", status=404), max_attempts=3
    )
    outcome = harness.worker.handle_message(_message(attempt=1, redelivered=False))
    assert outcome.requeue is True


def test_a_redelivered_outage_that_is_not_a_404_is_still_retried(
    make_harness: MakeHarness,
) -> None:
    harness = make_harness(
        fetch_error=RunInputUnavailable("internal_api_unavailable", status=503), max_attempts=3
    )
    outcome = harness.worker.handle_message(_message(attempt=1, redelivered=True))
    assert outcome.requeue is True


def test_a_contract_error_raised_during_a_run_is_never_requeued(make_harness: MakeHarness) -> None:
    # Attempt 1 of 3, so the attempt cap cannot be what refuses the retry: the classification is.
    # A replay of a malformed run only replays the bug.
    harness = make_harness(fetch_error=RunContractError("bad stored command"))
    outcome = harness.worker.handle_message(_message(attempt=1))
    assert outcome.requeue is False
    assert outcome.error_code == RunContractError.code


def test_an_unavailable_graph_engine_is_not_requeued(make_harness: MakeHarness) -> None:
    harness = make_harness(fetch_error=GraphEngineUnavailable("langgraph_not_installed"))
    outcome = harness.worker.handle_message(_message(attempt=1))
    assert outcome.requeue is False
    assert outcome.error_code == GraphEngineUnavailable.code


def test_an_unexpected_exception_is_contained_and_reported_by_class(
    make_harness: MakeHarness,
) -> None:
    harness = make_harness(fetch_error=RuntimeError(SUBJECT_SENTINEL))
    outcome = harness.worker.handle_message(_message())

    assert outcome.requeue is False
    assert outcome.error_code == "unhandled_worker_error"
    fields = harness.fields_of("agent.run_failed")
    assert fields["error_class"] == "RuntimeError"
    _assert_no_personal_data(harness.logger)


@pytest.mark.parametrize(
    ("error_class", "expected"),
    [
        (AuthorizationError, ("dlq", "dt-1")),
        (RunContractError, ("dlq", "dt-1")),
        (RunInputUnavailable, ("requeue", "dt-1")),
        (RunAdmissionRejected, ("requeue", "dt-1")),
    ],
)
def test_the_loop_applies_the_classification_to_the_broker(
    make_harness: MakeHarness, error_class: type[DocAgentError], expected: tuple[str, str]
) -> None:
    harness = make_harness(fetch_error=error_class("x"))
    consumer = FakeConsumer([_message()])
    harness.worker.run(consumer, max_messages=1)
    assert consumer.decisions == [expected]


# ============================================ 3. budgets narrow at consume time


def test_the_environment_limits_win_over_a_greedy_message(make_harness: MakeHarness) -> None:
    harness = make_harness()
    outcome = harness.worker.handle_message(
        _message(
            budgets={
                "max_tool_calls": 999,
                "max_graph_steps": 999,
                "run_timeout_seconds": 99999,
                "max_node_retries": 99,
            }
        )
    )
    assert outcome.state is not None
    effective = outcome.state.limits
    assert effective.max_graph_steps == harness.config.limits.max_graph_steps
    assert effective.max_tool_calls == harness.config.limits.max_tool_calls
    assert effective.run_timeout_s == harness.config.limits.run_timeout_s
    assert effective.max_node_retries == harness.config.limits.max_node_retries

    admitted = harness.fields_of("agent.run_admitted")
    assert admitted["effective_max_graph_steps"] == harness.config.limits.max_graph_steps
    assert admitted["effective_max_tool_calls"] == harness.config.limits.max_tool_calls
    assert admitted["budget_max_graph_steps"] == 999  # what was asked, for the audit record


def test_a_tighter_message_budget_actually_ends_the_run(make_harness: MakeHarness) -> None:
    # Behavioural, not cosmetic: three graph steps cannot complete the eight-node pipeline, so a
    # narrowed budget must produce a typed failure. Drop narrow() and this run completes.
    harness = make_harness()
    outcome = harness.worker.handle_message(_message(budgets={**BUDGETS, "max_graph_steps": 3}))
    assert outcome.failed
    assert outcome.error_code == RunStepLimitExceeded.code
    assert outcome.requeue is False  # an exhausted budget is a verdict


def test_a_tighter_timeout_reaches_the_graph(make_harness: MakeHarness) -> None:
    harness = make_harness()
    outcome = harness.worker.handle_message(_message(budgets={**BUDGETS, "run_timeout_seconds": 7}))
    assert outcome.state is not None
    assert outcome.state.limits.run_timeout_s == 7.0
    assert harness.fields_of("agent.run_admitted")["effective_run_timeout_s"] == 7.0


def test_concurrency_is_never_message_controlled(make_harness: MakeHarness) -> None:
    harness = make_harness()
    outcome = harness.worker.handle_message(_message())
    assert outcome.state is not None
    assert outcome.state.limits.max_concurrent_runs == harness.config.limits.max_concurrent_runs


# ============================================ the run scope comes from the store


def test_the_acl_version_and_roles_come_from_the_stored_command(make_harness: MakeHarness) -> None:
    # A message cannot name its own roles or ACL version: that is the whole reason `agent.runs`
    # carries a `plan_ref` and the API keeps the command.
    harness = make_harness()
    forged = {**IDENTITY, "acl_version": "acl-FORGED-9999"}
    harness.worker.handle_message(_message(identity=forged))

    ctx, _ = harness.factory_calls[0]
    assert ctx.acl_version == "acl-7"
    assert ctx.roles == frozenset({Role.READER})
    assert "acl-FORGED-9999" not in harness.logger.rendered()


def test_the_context_is_scoped_to_the_message_identifiers(make_harness: MakeHarness) -> None:
    harness = make_harness()
    harness.worker.handle_message(_message())
    ctx, run_input = harness.factory_calls[0]
    assert (ctx.tenant_id, ctx.run_id, ctx.correlation_id) == (
        "tenant-a",
        "run-1",
        "cid-0123456789ab",
    )
    assert ctx.corpus_id == "corpus-1"
    assert ctx.user_id == "user-1"
    assert run_input is harness.stored


def test_a_service_caller_becomes_the_context_principal(make_harness: MakeHarness) -> None:
    harness = make_harness()
    identity = {k: v for k, v in IDENTITY.items() if k != "user_id"} | {"service_id": "svc-1"}
    harness.worker.handle_message(_message(identity=identity))
    ctx, _ = harness.factory_calls[0]
    assert ctx.user_id == "svc-1"
    assert harness.fields_of("agent.run_admitted")["caller_kind"] == "service"


def test_the_stored_plan_reference_is_fetched_within_the_run_scope(
    make_harness: MakeHarness,
) -> None:
    harness = make_harness()
    harness.worker.handle_message(_message())
    assert harness.run_input.calls == [("plan/abc123", "run-1", "tenant-a")]


@pytest.mark.parametrize("roles", [frozenset(), frozenset({Role.PLATFORM_ADMIN})])
def test_a_caller_without_a_content_role_is_refused_before_any_port_is_built(
    make_harness: MakeHarness, stored_command: RunInput, roles: frozenset[Role]
) -> None:
    # platform_admin alone is refused by design: no tenant content without a logged exception.
    harness = make_harness(stored=stored_command.model_copy(update={"roles": roles}))
    outcome = harness.worker.handle_message(_message())
    assert outcome.error_code == AuthorizationError.code
    assert outcome.requeue is False
    assert harness.factory_calls == []


def test_a_stored_plan_that_drops_a_mandatory_review_is_refused(
    make_harness: MakeHarness, stored_command: RunInput
) -> None:
    # The stored plan is untrusted until re-validated: it was written by another process.
    stored = stored_command.model_copy(
        update={
            "policy": PolicySnapshot(
                review_required=True, rag_enabled=True, sensitivity=Sensitivity.CONFIDENTIAL
            )
        }
    )
    harness = make_harness(stored=stored)
    outcome = harness.worker.handle_message(_message())
    assert outcome.error_code == PlanValidationError.code
    assert outcome.requeue is False
    assert harness.factory_calls == []  # refused before a single port was constructed


def test_a_review_required_run_halts_and_is_acknowledged(
    make_harness: MakeHarness, stored_command: RunInput
) -> None:
    stored = stored_command.model_copy(
        update={
            "policy": PolicySnapshot(
                review_required=True, rag_enabled=True, sensitivity=Sensitivity.CONFIDENTIAL
            ),
            "plan": WorkflowPlan(
                workflow=WorkflowName.SUBJECT_REPORT,
                steps=CANONICAL_STEPS,
                review_required=True,
                review_reason_key="review.reason.policy_imposed",
                rationale_key="plan.rationale.subject_report",
            ),
        }
    )
    harness = make_harness(stored=stored)
    consumer = FakeConsumer([_message()])
    harness.worker.run(consumer, max_messages=1)

    assert harness.ledger.finishes[0][2] is RunStatus.AWAITING_REVIEW
    assert consumer.decisions == [("ack", "dt-1")]  # a halt is a decided outcome, not a failure
    assert harness.callback is not None
    assert harness.callback.payloads[0]["review_reason_key"] == "review.reason.policy_imposed"
    assert harness.worker.runs_done == 1


# ============================================================= the ledger write


def test_the_ledger_records_the_terminal_status_and_no_failure_code(
    make_harness: MakeHarness,
) -> None:
    harness = make_harness()
    harness.worker.handle_message(_message())
    assert harness.ledger.finishes == [("run-1", "tenant-a", RunStatus.COMPLETED, None)]


def test_the_ledger_records_the_failure_code_of_a_refused_run(make_harness: MakeHarness) -> None:
    harness = make_harness(fetch_error=AuthorizationError("denied"))
    harness.worker.handle_message(_message())
    assert harness.ledger.finishes == [
        ("run-1", "tenant-a", RunStatus.FAILED, AuthorizationError.code)
    ]


def test_a_ledger_write_failure_requeues_the_run_and_withholds_the_report(
    make_harness: MakeHarness,
) -> None:
    # The ledger is the source of truth for idempotency: if it cannot be written the run must come
    # back, not be reported as settled.
    harness = make_harness(ledger=FakeLedger(finish_error=RuntimeError(SUBJECT_SENTINEL)))
    outcome = harness.worker.handle_message(_message())

    assert outcome.requeue is True
    assert outcome.error_code == "ledger_unavailable"
    assert outcome.failed
    assert harness.callback is not None and harness.callback.payloads == []
    assert harness.worker.runs_done == 0 and harness.worker.runs_failed == 0
    _assert_no_personal_data(harness.logger)


def test_a_requeued_transient_failure_is_never_written_to_the_ledger(
    make_harness: MakeHarness,
) -> None:
    # A run going back to the durable queue is not settled, so no terminal row is written: the
    # ledger's lease expiry releases the claim, as it does for a worker that crashed mid-run.
    harness = make_harness(fetch_error=RunInputUnavailable("store down"))
    outcome = harness.worker.handle_message(_message(attempt=1))
    assert outcome.requeue is True
    assert harness.ledger.finishes == []
    assert harness.worker.runs_failed == 1  # the attempt still counts as a failed attempt


def test_a_requeued_run_stays_claimable_for_its_retry(make_harness: MakeHarness) -> None:
    """The retry AGENT_MAX_ATTEMPTS pays for must actually run, not be acked as a duplicate."""
    harness = make_harness(fetch_error=RunInputUnavailable("store down"))
    first = harness.worker.handle_message(_message(delivery_tag="dt-1", attempt=1))
    assert first.requeue is True
    retry = harness.worker.handle_message(_message(delivery_tag="dt-1", attempt=2))
    assert retry.duplicate is False  # the retry must actually run
    assert len(harness.run_input.calls) == 2


# =================================================================== the callback


def test_the_report_carries_identifiers_and_counts_only(make_harness: MakeHarness) -> None:
    """Exactly `RunCallback`'s fields, and not one more.

    This assertion used to list `corpus_id`, `plan_ref`, `attempt` and `document_count` as well,
    because `_report` was built from `job.log_fields()` -- a LOG projection -- rather than from
    `job.identity.log_fields()`, the identity envelope the callback contract actually declares.
    The API's `RunCallback` sets `extra="forbid"`, so those four turned every callback this
    worker sent into a 422. The suite could not see it, because the callback here is a fake that
    accepts any mapping. Measured against the live router, then fixed.
    """
    harness = make_harness()
    harness.worker.handle_message(_message())
    assert harness.callback is not None
    payload = harness.callback.payloads[0]
    assert set(payload) == {
        "tenant_id",
        "correlation_id",
        "run_id",
        "job_id",
        "caller_kind",
        "status",
        "error_code",
        "review_reason_key",
        "steps_used",
        "tool_calls_used",
        "section_count",
    }
    # NOT `RunStatus.COMPLETED.value`. The supervisor calls a finished run `completed`; the
    # callback's outcome vocabulary calls it `succeeded`, and the two were assumed identical.
    assert payload["status"] == "succeeded"
    assert payload["section_count"] == 1
    assert payload["tool_calls_used"] == 1


def test_every_reportable_status_is_in_the_callbacks_own_vocabulary() -> None:
    """The projection is the contract boundary, so it is checked against the contract.

    `RunStatus` and `RunCallback.status` are different vocabularies with a partial overlap, and
    `completed` -> `succeeded` is the one that mattered: a run that genuinely succeeded had its
    report refused with a 422 while the ledger had already recorded the success.
    """
    accepted = {"succeeded", "failed", "cancelled", "awaiting_review", "timed_out"}
    assert set(CALLBACK_STATUS.values()) <= accepted
    # Every status `_report` can actually be handed must have a projection.
    assert set(CALLBACK_STATUS) == {
        RunStatus.COMPLETED,
        RunStatus.AWAITING_REVIEW,
        RunStatus.FAILED,
    }


def test_a_non_terminal_status_is_refused_rather_than_reported_as_an_outcome() -> None:
    """`pending` and `running` are states, not outcomes; reporting one would be a false claim."""
    assert RunStatus.PENDING not in CALLBACK_STATUS
    assert RunStatus.RUNNING not in CALLBACK_STATUS


def test_the_report_never_carries_the_rendered_document(make_harness: MakeHarness) -> None:
    # The final state holds the report body, the chunk text and the question; the callback must
    # carry none of it. The API reads the content from its own stores.
    harness = make_harness()
    harness.worker.handle_message(_message())
    assert harness.callback is not None
    rendered = repr(harness.callback.payloads[0])
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered
    assert not FORBIDDEN_FIELDS.intersection(harness.callback.payloads[0])


def test_a_failed_run_reports_its_code_and_no_run_counts(make_harness: MakeHarness) -> None:
    harness = make_harness(fetch_error=AuthorizationError("denied"))
    harness.worker.handle_message(_message())
    assert harness.callback is not None
    payload = harness.callback.payloads[0]
    assert payload["status"] == RunStatus.FAILED.value
    assert payload["error_code"] == AuthorizationError.code
    assert "steps_used" not in payload  # no state to count


def test_a_callback_outage_does_not_change_the_outcome(make_harness: MakeHarness) -> None:
    harness = make_harness(callback_error=RuntimeError(SUBJECT_SENTINEL))
    outcome = harness.worker.handle_message(_message())
    assert outcome.status is RunStatus.COMPLETED
    assert outcome.requeue is False
    assert harness.fields_of("agent.callback_failed")["error_code"] == "callback_unavailable"
    assert harness.worker.runs_done == 1
    _assert_no_personal_data(harness.logger)


def test_a_worker_without_a_callback_still_settles_the_run(make_harness: MakeHarness) -> None:
    harness = make_harness(with_callback=False)
    outcome = harness.worker.handle_message(_message())
    assert outcome.status is RunStatus.COMPLETED
    assert len(harness.ledger.finishes) == 1


# ============================================ 5. the loop, concurrency, shutdown


def test_the_loop_handles_at_most_max_messages(make_harness: MakeHarness) -> None:
    harness = make_harness()
    consumer = FakeConsumer(
        [
            _message(delivery_tag="dt-1"),
            _message(delivery_tag="dt-2", identity={**IDENTITY, "run_id": "run-2"}),
            _message(delivery_tag="dt-3", identity={**IDENTITY, "run_id": "run-3"}),
        ]
    )
    assert harness.worker.run(consumer, max_messages=2) == 2
    assert len(consumer.pending) == 1


def test_the_loop_polls_with_the_configured_timeout(make_harness: MakeHarness) -> None:
    harness = make_harness()
    consumer = FakeConsumer([_message()])
    harness.worker.run(consumer, max_messages=1)
    assert consumer.poll_timeouts == [harness.config.poll_timeout_seconds]


def test_an_empty_queue_is_not_a_failure(make_harness: MakeHarness) -> None:
    harness = make_harness()
    consumer = FakeConsumer([])
    assert harness.worker.run(consumer, max_messages=1) == 0
    assert consumer.decisions == []
    assert json.loads(harness.heartbeat_path.read_text())["state"] == "idle"


def test_stop_before_the_first_poll_consumes_nothing(make_harness: MakeHarness) -> None:
    harness = make_harness()
    harness.worker.stop()
    consumer = FakeConsumer([_message()])
    assert harness.worker.run(consumer) == 0
    assert consumer.poll_timeouts == []
    assert consumer.decisions == []


def test_stop_during_a_run_finishes_the_current_delivery_only(make_harness: MakeHarness) -> None:
    # Clean shutdown: the loop never kills a run mid-flight, and it never starts another.
    harness = make_harness()
    harness.ledger.on_finish = harness.worker.stop
    consumer = FakeConsumer(
        [
            _message(delivery_tag="dt-1"),
            _message(delivery_tag="dt-2", identity={**IDENTITY, "run_id": "run-2"}),
        ]
    )
    assert harness.worker.run(consumer) == 1
    assert consumer.decisions == [("ack", "dt-1")]
    assert len(consumer.pending) == 1


def test_the_counters_count_runs_not_deliveries(make_harness: MakeHarness) -> None:
    harness = make_harness()
    consumer = FakeConsumer(
        [
            _message(delivery_tag="dt-1"),
            QueueMessage(delivery_tag="dt-2", body=b"{"),
        ]
    )
    harness.worker.run(consumer, max_messages=2)
    assert (harness.worker.runs_done, harness.worker.runs_failed) == (1, 1)
    beat = json.loads(harness.heartbeat_path.read_text())
    assert (beat["runs_done"], beat["runs_failed"]) == (1, 1)


def test_the_heartbeat_marks_processing_and_returns_to_idle(make_harness: MakeHarness) -> None:
    harness = make_harness()
    consumer = FakeConsumer([_message()])
    harness.worker.run(consumer, max_messages=1)
    assert json.loads(harness.heartbeat_path.read_text())["state"] == "idle"


def test_the_admission_gate_is_released_between_deliveries(
    make_harness: MakeHarness, limits: RunLimits
) -> None:
    # One gate for the whole worker, so the slot must be released on every path or the second
    # delivery would be refused with run_admission_rejected.
    single = limits.model_copy(update={"max_concurrent_runs": 1})
    harness = make_harness(run_limits=single)
    consumer = FakeConsumer(
        [
            _message(delivery_tag="dt-1"),
            _message(delivery_tag="dt-2", identity={**IDENTITY, "run_id": "run-2"}),
        ]
    )
    harness.worker.run(consumer, max_messages=2)
    assert consumer.decisions == [("ack", "dt-1"), ("ack", "dt-2")]
    assert harness.worker.runs_done == 2


def test_a_saturated_admission_gate_is_back_pressure_not_a_verdict(
    tmp_path: Path,
    logger: RecordingLogger,
    ports: Ports,
    limits: RunLimits,
    stored_command: RunInput,
) -> None:
    # A second run entering while one holds the only slot is refused, and that refusal is returned
    # to the durable queue rather than dropped: RabbitMQ is the queue, not this process.
    config = ConsumerConfig(
        heartbeat_path=tmp_path / "healthz",
        limits=limits.model_copy(update={"max_concurrent_runs": 1}),
    )
    run_input_port = FakeRunInputPort(stored_command)
    worker: AgentRunWorker

    # Hooked on `retrieve`, not on `analyse_subject`: the Decision Maker calls analyse_subject
    # *before* the graph takes an admission slot, so recursing from there would re-enter while no
    # slot is held and prove nothing. `retrieve` runs inside the slot, which is the state this
    # test is about.
    def reentrant_retrieve(subject: object, *, ctx: RequestContext, top_k: int) -> Any:
        # Simulates a concurrent delivery arriving while this run holds the slot.
        return worker.execute(_job(identity={**IDENTITY, "run_id": "run-2"}))

    # No extractor, so the Decision Maker keeps `subject_report`, whose `retrieve` is the hook.
    nested_ports = replace(ports, retrieve=reentrant_retrieve, extract_claims=None)
    worker = AgentRunWorker(
        config,
        ports_factory=lambda ctx, run_input: nested_ports,
        run_input=run_input_port,
        ledger=FakeLedger(),
        logger=logger,
    )
    outcome = worker.handle_message(_message(attempt=1))
    assert outcome.error_code == RunAdmissionRejected.code
    assert outcome.requeue is True


# ========================================================= 4. the log-leak sweep


def test_no_log_line_of_a_complete_run_carries_personal_data(make_harness: MakeHarness) -> None:
    harness = make_harness()
    harness.worker.run(FakeConsumer([_message()]), max_messages=1)
    assert len(harness.logger.calls) > 3  # the sweep is worthless over an empty log
    _assert_no_personal_data(harness.logger)


def test_every_log_line_of_a_run_carries_the_run_and_correlation_ids(
    make_harness: MakeHarness,
) -> None:
    harness = make_harness()
    harness.worker.run(FakeConsumer([_message()]), max_messages=1)
    for level, event, fields in harness.logger.calls:
        assert fields.get("run_id") == "run-1", (level, event)
        assert fields.get("correlation_id") == "cid-0123456789ab", (level, event)


def test_no_log_line_names_the_user_id(make_harness: MakeHarness) -> None:
    # In some deployments user_id is an email address, so it is never a log field.
    harness = make_harness()
    harness.worker.run(FakeConsumer([_message()]), max_messages=1)
    for _, event, fields in harness.logger.calls:
        assert "user_id" not in fields, event


def test_the_admitted_line_carries_the_scope_and_the_budgets_only(
    make_harness: MakeHarness,
) -> None:
    harness = make_harness()
    harness.worker.handle_message(_message())
    fields = harness.fields_of("agent.run_admitted")
    assert fields["acl_version"] == "acl-7"
    assert fields["role_count"] == 1
    assert fields["document_count"] == 1
    assert fields["plan_step_count"] == len(CANONICAL_STEPS)
    assert "document_ids" not in fields
    assert "subject_text" not in fields

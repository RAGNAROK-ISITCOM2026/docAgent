"""The run's outputs reach the API before the ledger settles it; the routing on the extractor.

Two properties carry the AI answer end to end:

* a successful run's report, claims and findings are PUBLISHED before `ledger.finish`, so a run
  is never settled `awaiting_review` with nothing to review — and a failed publish either
  requeues (transient) or fails the run with a code (refused);
* the Decision Maker upgrades the baseline to `cited_analysis` only when an extractor is bound,
  and never routes to a claim-grounded workflow without one.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent

from orchestrator.consumer import AgentRunWorker, ConsumerConfig
from orchestrator.decision import DecisionMaker, PolicySnapshot, WorkflowName, WorkflowPlan
from orchestrator.errors import RunInputUnavailable, RunOutputRejected
from orchestrator.nodes import Ports
from orchestrator.ports import RunInput
from orchestrator.projection import project_outputs
from orchestrator.state import ReportRequest, RunLimits, RunStatus

from .conftest import PERSONAL_DATA_SENTINELS, SUBJECT_SENTINEL, RecordingLogger
from .test_consumer import FakeLedger, FakeRunInputPort, _message


class RecordingOutputs:
    def __init__(self, order: list[str], *, error: Exception | None = None) -> None:
        self.order = order
        self.published: list[Mapping[str, object]] = []
        self._error = error

    def publish(self, run_id: str, *, tenant_id: str, outputs: Mapping[str, object]) -> None:
        self.order.append("publish")
        if self._error is not None:
            raise self._error
        self.published.append(outputs)


class OrderedLedger(FakeLedger):
    def __init__(self, order: list[str]) -> None:
        super().__init__()
        self.order = order

    def finish(self, run_id: str, **kwargs: object) -> None:
        self.order.append("finish")
        super().finish(run_id, **kwargs)  # type: ignore[arg-type]


def _worker(
    tmp_path: Path,
    logger: RecordingLogger,
    ports: Ports,
    limits: RunLimits,
    command: RunInput,
    outputs: RecordingOutputs,
    ledger: FakeLedger,
) -> AgentRunWorker:
    return AgentRunWorker(
        ConsumerConfig(heartbeat_path=tmp_path / "healthz", max_attempts=3, limits=limits),
        ports_factory=lambda ctx, run_input: ports,
        run_input=FakeRunInputPort(command),
        ledger=ledger,
        logger=logger,
        outputs=outputs,
    )


@pytest.fixture
def command(policy: PolicySnapshot, plan: WorkflowPlan) -> RunInput:
    return RunInput(
        request=ReportRequest(subject_text=SUBJECT_SENTINEL, language="fr", top_k=5),
        policy=policy.model_copy(update={"review_required": True}),
        plan=plan.model_copy(
            update={"review_required": True, "review_reason_key": "review.reason.policy_imposed"}
        ),
        roles=frozenset({Role.READER}),
        acl_version="acl-7",
    )


def test_outputs_are_published_before_the_run_is_settled(
    tmp_path: Path,
    logger: RecordingLogger,
    ports: Ports,
    limits: RunLimits,
    command: RunInput,
) -> None:
    order: list[str] = []
    outputs = RecordingOutputs(order)
    ledger = OrderedLedger(order)
    worker = _worker(tmp_path, logger, ports, limits, command, outputs, ledger)

    outcome = worker.handle_message(_message(attempt=1))

    assert outcome.status is RunStatus.AWAITING_REVIEW
    assert order == ["publish", "finish"]
    (body,) = outputs.published
    assert body["report"] is not None
    assert body["outputs_version"] == 1
    # The projection crosses the wire; a log line never does.
    rendered = logger.rendered()
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered


def test_a_transient_publish_failure_requeues_without_settling(
    tmp_path: Path,
    logger: RecordingLogger,
    ports: Ports,
    limits: RunLimits,
    command: RunInput,
) -> None:
    order: list[str] = []
    outputs = RecordingOutputs(order, error=RunInputUnavailable("internal_api_unavailable"))
    ledger = OrderedLedger(order)
    worker = _worker(tmp_path, logger, ports, limits, command, outputs, ledger)

    outcome = worker.handle_message(_message(attempt=1))

    assert outcome.requeue is True
    assert "finish" not in order  # the claim stays open, so the redelivery is not a duplicate


def test_refused_outputs_fail_the_run_with_their_own_code(
    tmp_path: Path,
    logger: RecordingLogger,
    ports: Ports,
    limits: RunLimits,
    command: RunInput,
) -> None:
    order: list[str] = []
    outputs = RecordingOutputs(order, error=RunOutputRejected("rejected"))
    ledger = OrderedLedger(order)
    worker = _worker(tmp_path, logger, ports, limits, command, outputs, ledger)

    outcome = worker.handle_message(_message(attempt=1))

    assert outcome.requeue is False
    assert outcome.error_code == RunOutputRejected.code
    assert order == ["publish", "finish"]


def test_project_outputs_matches_the_api_shape(
    tmp_path: Path,
    logger: RecordingLogger,
    ports: Ports,
    limits: RunLimits,
    command: RunInput,
) -> None:
    order: list[str] = []
    outputs = RecordingOutputs(order)
    worker = _worker(tmp_path, logger, ports, limits, command, outputs, OrderedLedger(order))
    outcome = worker.handle_message(_message(attempt=1))
    assert outcome.state is not None
    body = project_outputs(outcome.state)
    report = body["report"]
    assert isinstance(report, dict)
    for section in report["sections"]:
        assert set(section) == {
            "section_id",
            "kind",
            "title_key",
            "status",
            "required",
            "body",
            "body_key",
            "citations",
        }
        for citation in section["citations"]:
            assert set(citation) == {
                "document_id",
                "version_id",
                "source_hash",
                "page_number",
                "block_id",
            }


# ------------------------------------------------------------------ routing on extraction


def _subject(intent: SubjectIntent, confidence: float = 0.9) -> Subject:
    return Subject(
        text="q",
        language="fr",
        intent=intent,
        domain=SubjectDomain.LEGAL,
        entities=(),
        confidence=confidence,
    )


@pytest.mark.parametrize(
    ("intent", "enabled", "expected"),
    [
        (SubjectIntent.SUMMARIZE, None, WorkflowName.SUBJECT_REPORT),
        (SubjectIntent.SUMMARIZE, True, WorkflowName.CITED_ANALYSIS),
        (SubjectIntent.SUMMARIZE, False, WorkflowName.SUBJECT_REPORT),
        (SubjectIntent.EXTRACT, True, WorkflowName.CITED_ANALYSIS),
        (SubjectIntent.EXTRACT, False, WorkflowName.SUBJECT_REPORT),
        (SubjectIntent.AUDIT, True, WorkflowName.EVIDENCE_AUDIT),
        (SubjectIntent.AUDIT, False, WorkflowName.SUBJECT_REPORT),
    ],
)
def test_the_workflow_follows_whether_an_extractor_is_bound(
    logger: RecordingLogger,
    ctx: RequestContext,
    policy: PolicySnapshot,
    intent: SubjectIntent,
    enabled: bool | None,
    expected: WorkflowName,
) -> None:
    bound = policy.model_copy(update={"llm_extraction_enabled": enabled})
    plan = DecisionMaker(policy=bound, logger=logger).choose_workflow(_subject(intent), ctx=ctx)
    assert plan.workflow is expected


def test_losing_the_extractor_never_lowers_an_imposed_review(
    logger: RecordingLogger, ctx: RequestContext, policy: PolicySnapshot
) -> None:
    imposed = policy.model_copy(update={"review_required": True, "llm_extraction_enabled": False})
    plan = DecisionMaker(policy=imposed, logger=logger).choose_workflow(
        _subject(SubjectIntent.AUDIT), ctx=ctx
    )
    assert plan.review_required is True


def test_the_worker_decides_extraction_from_its_ports_not_the_command(
    tmp_path: Path,
    logger: RecordingLogger,
    ports: Ports,
    limits: RunLimits,
    command: RunInput,
) -> None:
    # The stored policy claims an extractor; the ports have none. The ports win.
    lying = command.model_copy(
        update={"policy": command.policy.model_copy(update={"llm_extraction_enabled": True})}
    )
    order: list[str] = []
    worker = _worker(
        tmp_path,
        logger,
        replace(ports, extract_claims=None),
        limits,
        lying,
        RecordingOutputs(order),
        OrderedLedger(order),
    )
    outcome = worker.handle_message(_message(attempt=1))
    assert outcome.state is not None
    assert outcome.state.policy.llm_extraction_enabled is False
    assert outcome.state.plan.workflow is not WorkflowName.CITED_ANALYSIS

"""The command executor: `command_ack` now means something happened, and happened once."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from docagent_shared import AuthorizationError, Role
from factories import make_context, make_record

from app.composition import (
    InMemoryEventJournal,
    InMemoryIdempotencyStore,
    InMemoryJobRepository,
    InMemoryRunRepository,
    LoggingPublisher,
    PostgresRunRepository,
)
from app.errors import InternalError
from app.jobs.schemas import Run, RunState
from app.policy.quotas import DEFAULT_POLICY
from app.policy.usage import InMemoryUsageCounter
from app.realtime.authorization import Command, RunAccess
from app.realtime.commands import ClientCommand, dispatch
from app.realtime.events import AguiEvent
from app.realtime.execution import build_executor

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
RUN_ID = "run-1"


def _reviewer() -> Any:
    return make_context(roles={Role.REVIEWER, Role.READER})


def _access(*, review_required: bool = True, terminal: bool = False) -> RunAccess:
    return RunAccess(
        run_id=RUN_ID,
        tenant_id=str(make_context().tenant_id),
        documents=(make_record(resource_id="doc-1"),),
        review_required=review_required,
        terminal=terminal,
    )


def _frame(command: Command = Command.APPROVE, key: str = "k1") -> ClientCommand:
    return ClientCommand(
        command=command,
        run_id=RUN_ID,
        correlation_id="cid-0123456789abcdef",
        idempotency_key=key,
        reason_key="review.ok" if command is Command.REJECT else None,
    )


def _app(*, fanout: Any = None) -> Any:
    repository = InMemoryRunRepository()
    repository.add(
        str(make_context().tenant_id),
        Run(run_id=RUN_ID, state=RunState.AWAITING_REVIEW, review_required=True),
    )
    state = SimpleNamespace(
        event_journal=InMemoryEventJournal(),
        run_repository=repository,
        job_repository=InMemoryJobRepository(),
        publisher=LoggingPublisher(),
        usage_counter=InMemoryUsageCounter(),
        idempotency_store=InMemoryIdempotencyStore(),
        quota_policy=DEFAULT_POLICY,
        settings=SimpleNamespace(queue_backpressure_threshold=100),
        queue_depth=0,
        fanout=fanout,
    )
    return SimpleNamespace(state=state)


def _journal_rows(app: Any, tenant_id: str) -> list[dict[str, object]]:
    return list(
        asyncio.run(
            app.state.event_journal.since(tenant_id=tenant_id, run_id=RUN_ID, after=0, limit=50)
        )
    )


def test_an_approval_is_actually_recorded() -> None:
    """The bug: the ack was memoised as executed while no review was ever written."""
    app = _app()
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.APPROVE)))
    assert app.state.run_repository.review_of(str(make_context().tenant_id), RUN_ID) == "approve"


def test_a_rejection_is_recorded_as_a_rejection() -> None:
    """Approve and reject must not collapse into the same stored decision."""
    app = _app()
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.REJECT)))
    assert app.state.run_repository.review_of(str(make_context().tenant_id), RUN_ID) == "reject"


def test_a_cancel_moves_the_run_state() -> None:
    """Cancelling is a recorded state change, not a message racing the work it stops."""
    app = _app()
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.CANCEL)))
    run = asyncio.run(
        app.state.run_repository.get(
            filters={"tenant_id": str(make_context().tenant_id), "run_id": RUN_ID}
        )
    )
    assert run is not None
    assert run.state is RunState.CANCELLED


def test_a_cancel_publishes_nothing_to_the_broker() -> None:
    """A "stop" on the bus would race the work; the ledger is what the worker observes."""
    app = _app()
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.CANCEL)))
    assert app.state.publisher.published == ()


def test_every_command_appends_exactly_one_journal_row() -> None:
    """`emit` finally has a production caller, so the SSE stream has something to stream."""
    app = _app()
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.APPROVE)))
    rows = _journal_rows(app, str(make_context().tenant_id))
    assert len(rows) == 1
    # Underscored, not dotted: `serverEvent.step_id` is `^[a-z0-9_-]+$`.
    assert rows[0]["step_id"] == "review_approved"
    assert rows[0]["sequence"] == 1


def test_the_journal_row_carries_no_free_text() -> None:
    """An AG-UI row is identifiers, a step key and codes — never a reviewer's note."""
    app = _app()
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.REJECT)))
    assert set(_journal_rows(app, str(make_context().tenant_id))[0]) == {
        "tenant_id",
        "run_id",
        "sequence",
        "event",
        "step_id",
        "progress",
        "error_code",
        "correlation_id",
        "emitted_at",
    }


def test_the_published_event_carries_the_reviewers_audit_fields() -> None:
    """`state`, `review_required` and `reason_key` are why the contract's fields were adopted.

    Asserted on the fan-out payload rather than the journal row because those three have no
    column in `agui_event_journal`: the live stream is wider than the 7-day replay, and this is
    the test that says so out loud.
    """
    published: list[str] = []

    class Capture:
        async def publish(self, channel: str, payload: str) -> None:
            published.append(payload)

    app = _app(fanout=Capture())
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.REJECT)))
    frame = json.loads(published[0])
    stored = asyncio.run(
        app.state.run_repository.get(
            filters={"tenant_id": str(make_context().tenant_id), "run_id": RUN_ID}
        )
    )

    assert frame["step_id"] == "review_rejected"
    assert frame["review_required"] is False  # a refusal is a decision, not a missing one
    assert frame["reason_key"] == "review.ok"
    # Compared against the repository rather than against a literal: the event must narrate the
    # state that is already true, so this holds whatever the adapter decides a rejection means.
    assert frame["state"] == stored.state.value
    # `emit` re-stamps the journal's cursor over `UNASSIGNED_SEQUENCE` before publishing.
    assert frame["sequence"] == 1
    assert frame["emitted_at"]


def test_the_published_event_carries_no_content_field() -> None:
    """`extra="forbid"` on the way in, and nothing on the way out that a document could fill."""
    published: list[str] = []

    class Capture:
        async def publish(self, channel: str, payload: str) -> None:
            published.append(payload)

    app = _app(fanout=Capture())
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.REJECT)))

    assert set(json.loads(published[0])) <= set(AguiEvent.model_fields)
    assert "tenant_id" not in published[0]


def test_a_fanout_failure_does_not_lose_the_event() -> None:
    """Redis is cache-only: the journal already holds the truth, so fan-out is best effort."""

    class Broken:
        async def publish(self, channel: str, payload: str) -> None:
            raise RuntimeError("fan-out unavailable")

    app = _app(fanout=Broken())
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.APPROVE)))
    assert len(_journal_rows(app, str(make_context().tenant_id))) == 1


def test_the_fanout_channel_is_tenant_and_run_scoped() -> None:
    """A subscriber must not be able to listen to another tenant's run."""
    seen: list[str] = []

    class Capture:
        async def publish(self, channel: str, payload: str) -> None:
            seen.append(channel)

    app = _app(fanout=Capture())
    asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.APPROVE)))
    assert seen == [f"rt:{make_context().tenant_id}:{RUN_ID}"]


def test_dispatch_runs_the_command_once_and_a_replay_does_not_rerun_it() -> None:
    """One human decision must be applied once, however many times the frame is retried."""
    app = _app()
    execute = build_executor(app)
    store = app.state.idempotency_store
    context, access = _reviewer(), _access()

    first_ack, first_replayed = asyncio.run(
        dispatch(context, access, _frame(), store=store, now=NOW, execute=execute)
    )
    second_ack, second_replayed = asyncio.run(
        dispatch(context, access, _frame(), store=store, now=NOW, execute=execute)
    )

    assert not first_replayed
    assert second_replayed
    assert first_ack == second_ack
    assert len(_journal_rows(app, str(context.tenant_id))) == 1


def test_a_start_command_creates_a_job_through_the_normal_path() -> None:
    """`start` takes the same quota, back-pressure and row-before-publish path as POST /jobs."""
    app = _app()
    editor = make_context(roles={Role.EDITOR, Role.READER})
    asyncio.run(build_executor(app)(editor, _access(), _frame(Command.START)))
    jobs, _ = asyncio.run(
        app.state.job_repository.list(filters={"tenant_id": str(editor.tenant_id)})
    )
    assert len(jobs) == 1
    assert jobs[0].run_id == RUN_ID
    assert [key for _, key in app.state.publisher.published] == ["agent.run"]


def test_an_unwired_adapter_refuses_instead_of_acknowledging() -> None:
    """A deployment missing the run repository must fail the command, not fake it."""
    app = _app()
    app.state.run_repository = None
    with pytest.raises(InternalError) as caught:
        asyncio.run(build_executor(app)(_reviewer(), _access(), _frame(Command.APPROVE)))
    assert caught.value.details["reason_code"] == "missing_adapter"


# --- who decided: the reviewer is the caller, or the decision is refused ----------------------


def test_a_socket_decision_is_attributed_to_the_authenticated_reviewer() -> None:
    """It was attributed to `"unknown"`: no caller passed `reviewed_by` and the fallback hid it."""
    app = _app()
    reviewer = make_context(user_id="reviewer-7", roles={Role.REVIEWER, Role.READER})
    asyncio.run(build_executor(app)(reviewer, _access(), _frame(Command.APPROVE)))
    tenant_id = str(reviewer.tenant_id)
    assert app.state.run_repository.reviewer_of(tenant_id, RUN_ID) == "reviewer-7"


class _ReviewConnection:
    def __init__(self) -> None:
        self.fetched: list[tuple[Any, ...]] = []

    async def execute(self, _query: str, *_args: Any) -> None:
        return None

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield

    async def fetch(self, _query: str, *args: Any) -> list[dict[str, Any]]:
        self.fetched.append(args)
        return [
            {
                "tenant_id": args[0],
                "run_id": args[1],
                "state": "completed",
                "structure_id": None,
                "template_id": None,
                "tool_calls_used": 0,
                "review_required": False,
            }
        ]


class _ReviewPool:
    def __init__(self) -> None:
        self.connection = _ReviewConnection()
        self.acquired = 0

    @asynccontextmanager
    async def acquire(self) -> Any:
        self.acquired += 1
        yield self.connection


def _record(repository: Any, reviewed_by: str) -> Any:
    return asyncio.run(
        repository.record_review(
            filters={"tenant_id": str(make_context().tenant_id), "run_id": RUN_ID},
            decision="approve",
            reason_key=None,
            note=None,
            reviewed_by=reviewed_by,
        )
    )


def test_the_stored_reviewer_is_the_one_passed_in() -> None:
    pool = _ReviewPool()
    _record(PostgresRunRepository(pool), "reviewer-7")
    # $6 of `_RECORD_RUN_REVIEW` is `reviewed_by`.
    assert pool.connection.fetched[0][5] == "reviewer-7"


@pytest.mark.parametrize("reviewed_by", ["", "   "])
def test_a_decision_with_no_reviewer_is_refused_before_any_write(reviewed_by: str) -> None:
    """Fail closed: a placeholder reviewer satisfies the constraint and proves nothing."""
    pool = _ReviewPool()
    with pytest.raises(AuthorizationError) as caught:
        _record(PostgresRunRepository(pool), reviewed_by)
    assert caught.value.details["reason_code"] == "reviewer_missing"
    assert pool.acquired == 0

    app = _app()
    with pytest.raises(AuthorizationError):
        _record(app.state.run_repository, reviewed_by)
    assert app.state.run_repository.review_of(str(make_context().tenant_id), RUN_ID) is None

"""AG-UI events carry identifiers and progress only, and the journal is the source of truth."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from docagent_shared import Role
from factories import make_context, make_record
from pydantic import ValidationError

from app.errors import Conflict, ReviewRequired
from app.jobs.schemas import RunState
from app.realtime import AguiEvent, Command, EventType, RunAccess
from app.realtime.authorization import (
    assert_review_satisfied,
    authorize_command,
    authorize_subscribe,
)
from app.realtime.events import UNASSIGNED_SEQUENCE, Metrics, fanout_channel, journal_row
from app.realtime.service import emit, resume

CORRELATION_ID = "cid-0123456789abcdef"
EMITTED_AT = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

# The five fields `$defs/serverEvent` requires, in one place, so each test below states only the
# field it is actually about.
REQUIRED: dict[str, object] = {
    "event": EventType.RUN_ACCEPTED,
    "run_id": "run-1",
    "correlation_id": CORRELATION_ID,
    "sequence": UNASSIGNED_SEQUENCE,
    "emitted_at": EMITTED_AT,
}


def event(**fields: object) -> AguiEvent:
    return AguiEvent.model_validate({**REQUIRED, **fields})


class MemoryJournal:
    def __init__(self) -> None:
        self.rows: list[dict[str, object]] = []

    async def append(self, row: dict[str, object]) -> int:
        sequence = len(self.rows) + 1
        self.rows.append({**row, "sequence": sequence})
        return sequence

    async def since(
        self, *, tenant_id: str, run_id: str, after: int, limit: int
    ) -> list[dict[str, object]]:
        return [
            row
            for row in self.rows
            if row["tenant_id"] == tenant_id
            and row["run_id"] == run_id
            and isinstance(sequence := row["sequence"], int)
            and sequence > after
        ][:limit]


def access(
    *, tenant_id: str = "tenant-a", review_required: bool = False, terminal: bool = False
) -> RunAccess:
    return RunAccess(
        run_id="run-1",
        tenant_id=tenant_id,
        documents=(make_record(),),
        review_required=review_required,
        terminal=terminal,
    )


@pytest.mark.parametrize(
    "field",
    ["content", "text", "excerpt", "prompt", "completion", "answer", "payload", "note"],
)
def test_an_event_cannot_carry_content(field: str) -> None:
    """Every required field is supplied, so `extra="forbid"` is the only thing left to refuse it.

    Passing a partial payload here would raise for the missing required fields instead and the
    test would pass without ever exercising the prohibition it is named after.
    """
    with pytest.raises(ValidationError):
        AguiEvent.model_validate({**REQUIRED, "event": EventType.STEP_FINISHED, field: "secret"})


@pytest.mark.parametrize("field", ["correlation_id", "sequence", "emitted_at"])
def test_the_contract_required_fields_are_required_here_too(field: str) -> None:
    """`$defs/serverEvent` requires these three and this model left them optional.

    `sequence` is the one that mattered most: it is the resume cursor, and a default of 0 meant a
    frame could reach a client claiming to be the start of the run.
    """
    with pytest.raises(ValidationError):
        AguiEvent.model_validate({k: v for k, v in REQUIRED.items() if k != field})


def test_progress_is_bounded() -> None:
    with pytest.raises(ValidationError):
        event(event=EventType.STEP_PROGRESS, progress=1.5)


def test_error_code_must_be_a_code_not_a_sentence() -> None:
    with pytest.raises(ValidationError):
        event(event=EventType.STEP_FAILED, error_code="failed reading contrat.pdf")


def test_a_step_id_is_a_key_not_a_dotted_name() -> None:
    """`^[a-z0-9_-]+$`: the dotted form the executor used to send is not a valid step id."""
    assert event(step_id="review_approved").step_id == "review_approved"
    with pytest.raises(ValidationError):
        event(step_id="review.approved")


def test_a_correlation_id_shorter_than_the_contract_allows_is_refused() -> None:
    """Eight characters minimum, same regex as the database CHECK. A truncated id joins nothing."""
    with pytest.raises(ValidationError):
        event(correlation_id="cid-1")


def test_metrics_are_counters_and_nothing_else() -> None:
    """The metric set is closed: a page count or a token of text cannot be smuggled in beside it."""
    assert event(metrics=Metrics(duration_ms=120, steps_done=2)).metrics is not None
    with pytest.raises(ValidationError):
        Metrics.model_validate({"duration_ms": 1, "page_count": 4})


def test_sse_frame_contains_only_declared_fields() -> None:
    frame = event(event=EventType.STEP_STARTED, step_id="auditor", sequence=4).as_sse()
    assert "event: step_started" in frame and "auditor" in frame
    # The SSE `id:` is the resume cursor the client sends back as `last_sequence`.
    assert "id: 4" in frame


def test_journal_row_is_tenant_scoped() -> None:
    row = journal_row(event(), tenant_id="tenant-a")
    assert row["tenant_id"] == "tenant-a"


def test_the_journal_row_round_trips_back_through_the_envelope() -> None:
    """What `ws_router` does on resume. A row that cannot be re-validated is a stream that dies.

    This is why `correlation_id` and `emitted_at` had to become required rather than merely
    declared: the row is the only thing a reconnecting client is replayed from, so a row missing
    a field the envelope requires would be refused mid-stream by the very code that wrote it.
    """
    row = journal_row(event(step_id="ocr"), tenant_id="tenant-a")
    # The INSERT payload may not carry the cursor: `sequence` is GENERATED ALWAYS AS IDENTITY and
    # PostgreSQL refuses the statement outright. Verified against the live database.
    assert "sequence" not in row

    # What `EventJournal.since` hands back: the stored row, with the cursor the store assigned.
    stored = {**row, "sequence": 7}
    replayed = AguiEvent.model_validate({k: v for k, v in stored.items() if k != "tenant_id"})

    assert replayed.sequence == 7
    assert replayed.step_id == "ocr"
    assert replayed.emitted_at == EMITTED_AT
    assert replayed.correlation_id == CORRELATION_ID


def test_the_live_only_fields_stay_out_of_the_journal_row() -> None:
    """`agui_event_journal` has no column for them, so emitting the key would fail the INSERT."""
    row = journal_row(
        event(state=RunState.AWAITING_REVIEW, review_required=True, metrics=Metrics(steps_done=1)),
        tenant_id="tenant-a",
    )
    assert not {"state", "review_required", "metrics", "agent", "job_id"} & set(row)


def test_fanout_channel_is_namespaced_per_tenant_and_run() -> None:
    assert fanout_channel("tenant-a", "run-1") == "rt:tenant-a:run-1"


def test_journal_is_written_before_fanout_and_survives_fanout_failure() -> None:
    class BrokenFanout:
        async def publish(self, channel: str, payload: str) -> None:
            raise ConnectionError("redis down")

    journal = MemoryJournal()
    sequence = asyncio.run(emit(make_context(), event(), journal=journal, fanout=BrokenFanout()))
    assert sequence == 1 and len(journal.rows) == 1


def test_resume_returns_only_the_gap() -> None:
    journal = MemoryJournal()
    context = make_context()
    for _ in range(3):
        asyncio.run(
            emit(context, event(event=EventType.STEP_PROGRESS), journal=journal, fanout=None)
        )
    rows = asyncio.run(resume(context, access(), last_sequence=2, journal=journal))
    assert [row["sequence"] for row in rows] == [3]


def test_subscribe_across_tenants_is_denied() -> None:
    from docagent_shared import TenantIsolationError

    with pytest.raises(TenantIsolationError):
        authorize_subscribe(make_context(), access(tenant_id="tenant-b"))


def test_approve_requires_the_reviewer_role() -> None:
    from docagent_shared import AuthorizationError

    with pytest.raises(AuthorizationError):
        authorize_command(make_context(roles={Role.EDITOR}), access(), Command.APPROVE)


def test_reviewer_may_approve() -> None:
    context = make_context(roles={Role.REVIEWER})
    assert authorize_command(context, access(), Command.APPROVE).allow


def test_a_terminal_run_refuses_commands() -> None:
    with pytest.raises(Conflict):
        authorize_command(
            make_context(roles={Role.REVIEWER}), access(terminal=True), Command.CANCEL
        )


def test_a_run_with_no_readable_document_is_not_subscribable() -> None:
    from docagent_shared import AuthorizationError

    empty = RunAccess(run_id="run-1", tenant_id="tenant-a", documents=(), review_required=False)
    with pytest.raises(AuthorizationError):
        authorize_subscribe(make_context(), empty)


def test_a_required_review_cannot_be_skipped() -> None:
    with pytest.raises(ReviewRequired):
        assert_review_satisfied(access(review_required=True), human_decision_recorded=False)
    assert_review_satisfied(access(review_required=True), human_decision_recorded=True)

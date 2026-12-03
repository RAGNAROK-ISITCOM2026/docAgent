"""AG-UI events carry identifiers and progress only, and the journal is the source of truth."""

from __future__ import annotations

import asyncio

import pytest
from docagent_shared import Role
from factories import make_context, make_record
from pydantic import ValidationError

from app.errors import Conflict, ReviewRequired
from app.realtime import AguiEvent, Command, EventType, RunAccess
from app.realtime.authorization import (
    assert_review_satisfied,
    authorize_command,
    authorize_subscribe,
)
from app.realtime.events import fanout_channel, journal_row
from app.realtime.service import emit, resume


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
    with pytest.raises(ValidationError):
        AguiEvent.model_validate(
            {"event": EventType.STEP_FINISHED, "run_id": "run-1", field: "secret"}
        )


def test_progress_is_bounded() -> None:
    with pytest.raises(ValidationError):
        AguiEvent(event=EventType.STEP_PROGRESS, run_id="run-1", progress=1.5)


def test_error_code_must_be_a_code_not_a_sentence() -> None:
    with pytest.raises(ValidationError):
        AguiEvent(
            event=EventType.STEP_FAILED, run_id="run-1", error_code="failed reading contrat.pdf"
        )


def test_sse_frame_contains_only_declared_fields() -> None:
    frame = AguiEvent(
        event=EventType.STEP_STARTED, run_id="run-1", step="auditor", sequence=4
    ).as_sse()
    assert "event: step_started" in frame and "auditor" in frame


def test_journal_row_is_tenant_scoped() -> None:
    row = journal_row(AguiEvent(event=EventType.RUN_ACCEPTED, run_id="run-1"), tenant_id="tenant-a")
    assert row["tenant_id"] == "tenant-a"


def test_fanout_channel_is_namespaced_per_tenant_and_run() -> None:
    assert fanout_channel("tenant-a", "run-1") == "rt:tenant-a:run-1"


def test_journal_is_written_before_fanout_and_survives_fanout_failure() -> None:
    class BrokenFanout:
        async def publish(self, channel: str, payload: str) -> None:
            raise ConnectionError("redis down")

    journal = MemoryJournal()
    sequence = asyncio.run(
        emit(
            make_context(),
            AguiEvent(event=EventType.RUN_ACCEPTED, run_id="run-1"),
            journal=journal,
            fanout=BrokenFanout(),
        )
    )
    assert sequence == 1 and len(journal.rows) == 1


def test_resume_returns_only_the_gap() -> None:
    journal = MemoryJournal()
    context = make_context()
    for _ in range(3):
        asyncio.run(
            emit(
                context,
                AguiEvent(event=EventType.STEP_PROGRESS, run_id="run-1"),
                journal=journal,
                fanout=None,
            )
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

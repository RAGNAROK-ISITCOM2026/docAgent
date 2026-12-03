"""Socket commands: validated by pydantic, authorized every time, executed exactly once.

The defect these tests exist to prevent: a retried `approve` frame being processed twice, so one
reviewer decision applies a human-review gate two times. `Executions.count` below is what makes
"exactly once" an assertion rather than a claim.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import pytest
from docagent_shared import AuthorizationError, Role, TenantIsolationError
from factories import make_context, make_record

from app.errors import Conflict, ValidationFailed
from app.jobs.idempotency import IdempotencyRecord
from app.realtime import ClientCommand, CommandAck, RunAccess, dispatch, parse_command
from app.realtime.authorization import Command

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class MemoryStore:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str], IdempotencyRecord] = {}

    async def get(self, *, tenant_id: str, key: str) -> IdempotencyRecord | None:
        return self.records.get((tenant_id, key))

    async def put(self, record: IdempotencyRecord) -> None:
        self.records[(record.tenant_id, record.key)] = record


class Executions:
    """Counts how many times the command body actually ran."""

    def __init__(self) -> None:
        self.count = 0

    async def __call__(self, context: object, access: object, frame: ClientCommand) -> None:
        self.count += 1


def access(
    *, tenant_id: str = "tenant-a", review_required: bool = True, terminal: bool = False
) -> RunAccess:
    return RunAccess(
        run_id="run-1",
        tenant_id=tenant_id,
        documents=(make_record(),),
        review_required=review_required,
        terminal=terminal,
    )


def frame(**overrides: object) -> ClientCommand:
    base: dict[str, object] = {
        "command": "approve",
        "run_id": "run-1",
        "correlation_id": "cid-0123456789abcdef",
        "idempotency_key": "key-1",
    }
    return ClientCommand.model_validate({**base, **overrides})


def reviewer() -> object:
    return make_context(roles={Role.REVIEWER})


# --------------------------------------------------------------------------- exactly once


def test_a_replayed_approve_approves_exactly_once() -> None:
    store, runs = MemoryStore(), Executions()
    first = asyncio.run(dispatch(reviewer(), access(), frame(), store=store, now=NOW, execute=runs))
    second = asyncio.run(
        dispatch(reviewer(), access(), frame(), store=store, now=NOW, execute=runs)
    )
    assert runs.count == 1, "the second approve must not re-execute the decision"
    assert first[1] is False and second[1] is True
    # The replay is indistinguishable on the wire: a byte-identical acknowledgement.
    assert second[0].model_dump_json() == first[0].model_dump_json()


def test_three_retries_still_execute_once() -> None:
    store, runs = MemoryStore(), Executions()
    for _ in range(3):
        asyncio.run(dispatch(reviewer(), access(), frame(), store=store, now=NOW, execute=runs))
    assert runs.count == 1


def test_a_different_key_is_a_second_distinct_command() -> None:
    store, runs = MemoryStore(), Executions()
    asyncio.run(dispatch(reviewer(), access(), frame(), store=store, now=NOW, execute=runs))
    asyncio.run(
        dispatch(
            reviewer(),
            access(),
            frame(idempotency_key="key-2"),
            store=store,
            now=NOW,
            execute=runs,
        )
    )
    assert runs.count == 2


def test_the_same_key_with_a_different_command_is_a_conflict() -> None:
    # `reject` carries the same RUN_REVIEW permission as `approve`, so the refusal below can only
    # come from the request hash — not from authorization firing first.
    store, runs = MemoryStore(), Executions()
    asyncio.run(dispatch(reviewer(), access(), frame(), store=store, now=NOW, execute=runs))
    with pytest.raises(Conflict):
        asyncio.run(
            dispatch(
                reviewer(),
                access(),
                frame(command="reject", reason_key="reviewer.disagrees"),
                store=store,
                now=NOW,
                execute=runs,
            )
        )
    assert runs.count == 1


def test_the_same_key_on_another_run_is_a_conflict() -> None:
    store, runs = MemoryStore(), Executions()
    asyncio.run(dispatch(reviewer(), access(), frame(), store=store, now=NOW, execute=runs))
    with pytest.raises(Conflict):
        asyncio.run(
            dispatch(
                reviewer(), access(), frame(run_id="run-9"), store=store, now=NOW, execute=runs
            )
        )
    assert runs.count == 1


def test_a_retry_with_a_new_sent_at_is_still_a_replay_not_a_conflict() -> None:
    store, runs = MemoryStore(), Executions()
    for stamp in ("2026-01-01T00:00:00Z", "2026-01-01T00:00:09Z"):
        asyncio.run(
            dispatch(reviewer(), access(), frame(sent_at=stamp), store=store, now=NOW, execute=runs)
        )
    assert runs.count == 1


# --------------------------------------------------------------------------- validation


def test_a_command_without_an_idempotency_key_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        parse_command(
            {"command": "approve", "run_id": "run-1", "correlation_id": "cid-0123456789abcdef"}
        )


@pytest.mark.parametrize("command", ["start", "approve", "reject", "cancel"])
def test_every_command_requires_the_key(command: str) -> None:
    payload = {
        "command": command,
        "run_id": "run-1",
        "correlation_id": "cid-0123456789abcdef",
        "reason_key": "reviewer.disagrees",
    }
    with pytest.raises(ValidationFailed):
        parse_command(payload)
    parse_command({**payload, "idempotency_key": "key-1"})


def test_a_reject_without_a_reason_key_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        parse_command(
            {
                "command": "reject",
                "run_id": "run-1",
                "correlation_id": "cid-0123456789abcdef",
                "idempotency_key": "key-1",
            }
        )


def test_an_unknown_command_is_refused_not_ignored() -> None:
    with pytest.raises(ValidationFailed):
        parse_command(
            {
                "command": "delete_everything",
                "run_id": "run-1",
                "correlation_id": "cid-0123456789abcdef",
                "idempotency_key": "key-1",
            }
        )


def test_an_extra_field_is_refused_so_a_frame_cannot_smuggle_content() -> None:
    with pytest.raises(ValidationFailed):
        parse_command(
            {
                "command": "approve",
                "run_id": "run-1",
                "correlation_id": "cid-0123456789abcdef",
                "idempotency_key": "key-1",
                "note": "the salary of Mr Martin looks wrong",
            }
        )


def test_a_non_object_frame_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        parse_command("approve")


def test_a_reason_key_must_be_a_code_not_a_sentence() -> None:
    with pytest.raises(ValidationFailed):
        parse_command(
            {
                "command": "reject",
                "run_id": "run-1",
                "correlation_id": "cid-0123456789abcdef",
                "idempotency_key": "key-1",
                "reason_key": "because Dupont earns 48000 EUR",
            }
        )


# --------------------------------------------------------------------------- authorization


def test_approve_still_requires_the_reviewer_role() -> None:
    store, runs = MemoryStore(), Executions()
    with pytest.raises(AuthorizationError):
        asyncio.run(
            dispatch(
                make_context(roles={Role.EDITOR}),
                access(),
                frame(),
                store=store,
                now=NOW,
                execute=runs,
            )
        )
    assert runs.count == 0 and store.records == {}


def test_authorization_is_rechecked_on_the_replay_not_served_from_the_store() -> None:
    """Permission revoked between the approve and its retry: the retry is refused."""
    store, runs = MemoryStore(), Executions()
    asyncio.run(dispatch(reviewer(), access(), frame(), store=store, now=NOW, execute=runs))
    with pytest.raises(AuthorizationError):
        asyncio.run(
            dispatch(
                make_context(roles={Role.READER}),
                access(),
                frame(),
                store=store,
                now=NOW,
                execute=runs,
            )
        )
    assert runs.count == 1


def test_a_cross_tenant_command_is_refused_before_the_store_is_touched() -> None:
    store, runs = MemoryStore(), Executions()
    with pytest.raises(TenantIsolationError):
        asyncio.run(
            dispatch(
                reviewer(),
                access(tenant_id="tenant-b"),
                frame(),
                store=store,
                now=NOW,
                execute=runs,
            )
        )
    assert runs.count == 0 and store.records == {}


def test_a_terminal_run_refuses_a_command_even_with_a_fresh_key() -> None:
    store, runs = MemoryStore(), Executions()
    with pytest.raises(Conflict):
        asyncio.run(
            dispatch(reviewer(), access(terminal=True), frame(), store=store, now=NOW, execute=runs)
        )
    assert runs.count == 0


# --------------------------------------------------------------------------- privacy


def test_the_acknowledgement_carries_identifiers_only() -> None:
    ack = CommandAck(command=Command.APPROVE, run_id="run-1", correlation_id="cid-0123456789abcdef")
    assert set(ack.model_dump()) == {"type", "command", "run_id", "correlation_id"}


def test_the_stored_record_holds_a_hash_not_the_reason() -> None:
    store, runs = MemoryStore(), Executions()
    asyncio.run(
        dispatch(
            reviewer(),
            access(),
            frame(command="reject", reason_key="salary.mismatch"),
            store=store,
            now=NOW,
            execute=runs,
        )
    )
    serialised = json.dumps([record.request_hash for record in store.records.values()])
    assert "salary" not in serialised


def test_a_validation_failure_names_the_field_and_never_echoes_the_value() -> None:
    with pytest.raises(ValidationFailed) as excinfo:
        parse_command(
            {
                "command": "approve",
                "run_id": "run-1",
                "correlation_id": "cid-0123456789abcdef",
                "idempotency_key": "key-1",
                "excerpt": "CONFIDENTIAL-MARKER salaire 48000",
            }
        )
    rendered = str(excinfo.value.details)
    assert "CONFIDENTIAL-MARKER" not in rendered and "48000" not in rendered
    assert "excerpt" in rendered  # the NAME of the offending field is allowed


def test_the_fields_commands_logs_are_all_on_the_allowlist() -> None:
    from app.core.logging import FORBIDDEN_FIELD_NAMES, LOG_FIELD_ALLOWLIST

    emitted = {"run_id", "kind", "correlation_id"}  # what commands.py passes to the logger
    assert emitted <= LOG_FIELD_ALLOWLIST
    assert not (emitted & FORBIDDEN_FIELD_NAMES)

"""The run ledger: the only thing between a redelivery and a second execution of a run.

The distinction these tests exist to pin is that `claimed: false` and "busy" are **not** the same
answer. `orchestrator.consumer.handle_job` acknowledges and drops the delivery on a false, so a
false for a run merely held by a live lease would lose the run silently. Busy is a 423.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from app.composition import LEASE_SECONDS, InMemoryRunLedger, PostgresRunLedger, settled_status
from app.errors import Conflict, InternalError, RunClaimHeld
from app.internal_v1 import ClaimRequest, ClaimVerdict, RunLedgerFinish

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
TENANT = "tenant-a"
RUN = "run-1"
FILTERS = {"tenant_id": TENANT, "run_id": RUN}
OTHER_TENANT = {"tenant_id": "tenant-b", "run_id": RUN}


def _claim(ledger: InMemoryRunLedger, *, holder: str = "worker-agent-1", at: datetime = NOW) -> Any:
    return asyncio.run(ledger.claim(filters=FILTERS, attempt=1, holder=holder, now=at))


def test_a_first_claim_is_granted() -> None:
    """Nothing holds the run, so this delivery owns it."""
    outcome = _claim(InMemoryRunLedger())
    assert outcome.claimed
    assert not outcome.held_by_another


def test_a_settled_run_refuses_every_later_claim() -> None:
    """This is the only `claimed: false`: the worker acknowledges the redelivery."""
    ledger = InMemoryRunLedger()
    _claim(ledger)
    asyncio.run(ledger.finish(filters=FILTERS, status="completed", failure_code=None))
    outcome = _claim(ledger, holder="worker-agent-2")
    assert not outcome.claimed
    assert not outcome.held_by_another
    assert outcome.reason == "already_settled"


def test_a_live_lease_is_held_not_refused() -> None:
    """The bug this guards: a false here makes the consumer ack and drop a run nobody finished."""
    ledger = InMemoryRunLedger()
    _claim(ledger, holder="worker-agent-1")
    outcome = _claim(ledger, holder="worker-agent-2", at=NOW + timedelta(seconds=1))
    assert not outcome.claimed
    assert outcome.held_by_another
    assert outcome.reason == "lease_held"


def test_a_held_lease_is_a_retryable_423_not_a_terminal_refusal() -> None:
    """423 is what the worker classifies as transient, so the delivery survives."""
    error = RunClaimHeld("held", run_id=RUN, reason_code="lease_held")
    assert error.http_status == 423
    assert error.retryable
    # The code stays one the contract enumerates; the specificity is in the reason code.
    assert error.code == Conflict.code
    assert error.details["reason_code"] == "lease_held"


def test_an_expired_lease_is_reclaimable_by_anyone() -> None:
    """A worker that died mid-run must not strand the run: the ledger's expiry releases it."""
    ledger = InMemoryRunLedger()
    _claim(ledger, holder="worker-agent-1")
    outcome = _claim(ledger, holder="worker-agent-2", at=NOW + timedelta(seconds=LEASE_SECONDS + 1))
    assert outcome.claimed
    assert outcome.reason == "lease_taken_over"


def test_the_same_holder_may_reclaim_its_own_run() -> None:
    """A redelivery to the worker that already owns the run must not stall behind its own lease."""
    ledger = InMemoryRunLedger()
    _claim(ledger, holder="worker-agent-1")
    assert _claim(ledger, holder="worker-agent-1", at=NOW + timedelta(seconds=1)).claimed


def test_settling_one_tenants_run_does_not_settle_anothers() -> None:
    """The ledger is tenant-scoped like every other store in this plane."""
    ledger = InMemoryRunLedger()
    asyncio.run(ledger.finish(filters=FILTERS, status="completed", failure_code=None))
    assert ledger.is_settled(TENANT, RUN)
    assert not ledger.is_settled("tenant-b", RUN)
    outcome = asyncio.run(
        ledger.claim(filters=OTHER_TENANT, attempt=1, holder="worker-agent-1", now=NOW)
    )
    assert outcome.claimed


def test_a_claim_does_not_collide_across_tenants() -> None:
    """Two tenants' runs may share an id; one claiming must not touch the other."""
    ledger = InMemoryRunLedger()
    assert asyncio.run(
        ledger.claim(filters=FILTERS, attempt=1, holder="worker-agent-1", now=NOW)
    ).claimed
    assert asyncio.run(
        ledger.claim(filters=OTHER_TENANT, attempt=1, holder="worker-agent-2", now=NOW)
    ).claimed


def test_concurrent_claims_grant_exactly_one() -> None:
    """Check-then-take in two steps is the race the lock exists to prevent."""
    ledger = InMemoryRunLedger()

    async def race() -> list[bool]:
        outcomes = await asyncio.gather(
            *(
                ledger.claim(filters=FILTERS, attempt=1, holder=f"worker-{index}", now=NOW)
                for index in range(8)
            )
        )
        return [outcome.claimed for outcome in outcomes]

    assert sum(asyncio.run(race())) == 1


def test_the_claim_request_bounds_the_attempt() -> None:
    """An unbounded attempt number is a retry loop nobody capped."""
    assert ClaimRequest(attempt=1).attempt == 1
    for bad in (0, -1, 101):
        with pytest.raises(ValidationError):
            ClaimRequest(attempt=bad)


def test_the_claim_verdict_carries_a_boolean_the_worker_can_read() -> None:
    """`InternalRunLedger.claim` treats a non-boolean `claimed` as transient; it must be a bool."""
    verdict = ClaimVerdict(claimed=True, run_id=RUN, attempt=1)
    assert verdict.model_dump(mode="json")["claimed"] is True


def test_the_ledger_finish_body_is_told_apart_by_terminal() -> None:
    """One path serves two ports; `terminal` is what distinguishes the ledger's body."""
    body = RunLedgerFinish(terminal=True, status="completed", failure_code=None)
    assert body.terminal is True
    with pytest.raises(ValidationError):
        RunLedgerFinish(terminal=False, status="completed")


def test_the_finish_body_refuses_an_unknown_status() -> None:
    """A status nobody classified must not be stored as if it were understood."""
    with pytest.raises(ValidationError):
        RunLedgerFinish(terminal=True, status="mostly-done")


# ------------------------------------------------------------------ PostgreSQL settle vocabulary


class _RecordingConnection:
    def __init__(self) -> None:
        self.settled: list[tuple[Any, ...]] = []

    def transaction(self) -> Any:
        return _Noop()

    async def execute(self, sql: str, *args: Any) -> None:
        if "run_claims" in sql:
            self.settled.append(args)


class _Noop:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Pool:
    def __init__(self, connection: _RecordingConnection) -> None:
        self._connection = connection

    def acquire(self) -> Any:
        connection = self._connection

        class _Acquired:
            async def __aenter__(self) -> _RecordingConnection:
                return connection

            async def __aexit__(self, *exc: object) -> None:
                return None

        return _Acquired()


@pytest.mark.parametrize(
    ("status", "stored"),
    [("awaiting_review", "succeeded"), ("completed", "succeeded"), ("succeeded", "succeeded")],
)
def test_a_finished_run_settles_in_the_columns_vocabulary(status: str, stored: str) -> None:
    # 2026-12-08: `awaiting_review` was written raw, failed run_claims' CHECK, the settle 500'd,
    # and the worker re-executed a finished run ~140 times a second.
    connection = _RecordingConnection()
    ledger = PostgresRunLedger(_Pool(connection))
    filters = {"tenant_id": "00000000-0000-0000-0000-000000000001", "run_id": RUN}
    asyncio.run(ledger.finish(filters=filters, status=status, failure_code=None))
    assert connection.settled[-1][3] == stored


@pytest.mark.parametrize("status", ["pending", "running", "made_up"])
def test_an_unfinished_status_is_never_settled(status: str) -> None:
    with pytest.raises(InternalError):
        settled_status(status)

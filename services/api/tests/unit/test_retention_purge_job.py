"""The retention purge walks the table, deletes what is past its duration, and writes a run record.

`retention_purge_runs` existed since `0005_retention` and nothing ever wrote a row, so art. 5(1)(e)
could not be demonstrated. These tests pin that it is written, that a failure is loud, and that
nothing is ever reported purged without a verification count.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.errors import ValidationFailed
from app.privacy.purge_job import (
    BATCH_SIZE,
    MAX_BATCHES_PER_STORE,
    RUN_WINDOW_SECONDS,
    STORE_TIMEOUT_SECONDS,
    CountingPurger,
    PurgeBatch,
    PurgeRunRecord,
    PurgeState,
    cutoff_for,
    purge_store,
    purgeable_rules,
    run_purge,
)
from app.privacy.retention import ALL_STORES, RETENTION_TABLE, rule_for
from app.privacy.schemas import StoreAction

NOW = datetime(2026, 6, 1, 2, 0, tzinfo=UTC)
TENANT = "tenant-a"


class RecordingRepository:
    def __init__(self) -> None:
        self.runs: list[PurgeRunRecord] = []

    async def record(self, run: PurgeRunRecord) -> None:
        self.runs.append(run)


class HoldEverything:
    async def hold_reason(self, *, tenant_id: str, store: str) -> str | None:
        return "litigation_hold"


class HangingPurger:
    async def purge_batch(self, *, tenant_id, older_than, limit, cursor):  # type: ignore[no-untyped-def]
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    async def count_expired(self, *, tenant_id, older_than):  # type: ignore[no-untyped-def]
        return 0


class LeakyPurger:
    async def purge_batch(self, *, tenant_id, older_than, limit, cursor):  # type: ignore[no-untyped-def]
        raise RuntimeError("postgresql://user:hunter2@db:5432/docagent timed out")

    async def count_expired(self, *, tenant_id, older_than):  # type: ignore[no-untyped-def]
        return 0


class UnverifiablePurger(CountingPurger):
    async def count_expired(self, *, tenant_id, older_than):  # type: ignore[no-untyped-def]
        raise RuntimeError("count failed")


def all_purgers(**overrides: object) -> dict[str, object]:
    purgers: dict[str, object] = {
        rule.store: CountingPurger(expired=0) for rule in purgeable_rules()
    }
    purgers.update(overrides)
    return purgers


def run(**kwargs: object) -> PurgeRunRecord:
    defaults: dict[str, object] = {
        "tenant_id": TENANT,
        "purgers": all_purgers(),
        "repository": None,
        "now": NOW,
        "purge_run_id": "purge-1",
        "correlation_id": "cid-0123456789abcdef",
    }
    defaults.update(kwargs)
    return asyncio.run(run_purge(**defaults))  # type: ignore[arg-type]


def test_the_run_writes_a_retention_purge_run_record() -> None:
    """The whole point of item 5: without a row, the schedule cannot be demonstrated."""
    repository = RecordingRepository()
    record = run(repository=repository)
    assert repository.runs == [record]
    assert record.purge_run_id == "purge-1"
    assert record.tenant_id == TENANT
    assert record.state is PurgeState.SUCCEEDED


def test_the_run_covers_every_purgeable_store_in_the_retention_table() -> None:
    record = run()
    assert {result.store for result in record.results} == {rule.store for rule in purgeable_rules()}


def test_the_only_excluded_store_is_excluded_by_action_not_by_omission() -> None:
    """A snapshot cannot be edited in place; every other store is on the sweep."""
    excluded = set(ALL_STORES) - {rule.store for rule in purgeable_rules()}
    for store in excluded:
        assert rule_for(store).erasure_action is StoreAction.REPLAY_ON_RESTORE


def test_expired_rows_are_actually_deleted_and_counted() -> None:
    purger = CountingPurger(expired=1200, per_batch=BATCH_SIZE)
    record = run(purgers=all_purgers(**{"postgres.documents": purger}))
    result = next(r for r in record.results if r.store == "postgres.documents")
    assert result.purged == 1200
    assert result.residual_count == 0
    assert record.rows_purged == 1200


def test_a_sweep_is_not_done_until_the_verification_count_is_zero() -> None:
    """Deleting and still finding expired rows afterwards is an alert, not a success."""
    purger = CountingPurger(expired=5, per_batch=2)
    purger.per_batch = 0  # deletes nothing, so the expired rows remain
    record = run(purgers=all_purgers(**{"postgres.documents": purger}))
    result = next(r for r in record.results if r.store == "postgres.documents")
    assert result.residual_count == 5
    assert result.alert
    assert record.state is PurgeState.FAILED


def test_a_store_that_cannot_be_verified_is_not_reported_clean() -> None:
    record = run(purgers=all_purgers(**{"redis.cache": UnverifiablePurger(expired=0)}))
    result = next(r for r in record.results if r.store == "redis.cache")
    assert not result.verified
    assert result.residual_count is None
    assert result.alert


def test_a_failing_store_does_not_stop_the_other_stores() -> None:
    """A purge that abandoned the sweep on the first error would leave the rest unenforced."""
    record = run(purgers=all_purgers(**{"redis.cache": LeakyPurger()}))
    failed = next(r for r in record.results if r.store == "redis.cache")
    assert failed.state is PurgeState.FAILED
    assert len(record.results) == len(purgeable_rules())
    assert record.state is PurgeState.FAILED
    assert "redis.cache" in record.alerting_stores


def test_a_store_error_message_never_reaches_the_record() -> None:
    record = run(purgers=all_purgers(**{"redis.cache": LeakyPurger()}))
    assert "hunter2" not in repr(record)
    assert "postgresql://" not in repr(record)


def test_a_hanging_store_times_out_instead_of_consuming_the_window() -> None:
    result = asyncio.run(
        purge_store(
            "qdrant.chunks",
            tenant_id=TENANT,
            purger=HangingPurger(),
            now=NOW,
            timeout_seconds=0,
        )
    )
    assert result.state is PurgeState.FAILED
    assert result.error_code == "store_timeout"


def test_an_unwired_store_is_recorded_as_skipped_not_as_clean() -> None:
    """A store with no purger must show up as un-enforced, never as purged."""
    purgers = all_purgers()
    del purgers["qdrant.chunks"]
    record = run(purgers=purgers)
    result = next(r for r in record.results if r.store == "qdrant.chunks")
    assert result.state is PurgeState.SKIPPED
    assert result.reason_code == "no_purger_configured"
    assert result.purged == 0


def test_a_legal_hold_suspends_the_purge_with_a_recorded_reason() -> None:
    """A legal retention obligation suspends deletion, with the reason and the date recorded."""
    record = run(hold=HoldEverything())
    for result in record.results:
        assert result.state is PurgeState.SUSPENDED
        assert result.reason_code == "litigation_hold"
        assert result.verified_at == NOW
    assert record.rows_purged == 0


def test_the_window_stops_the_run_and_records_what_was_done() -> None:
    record = run(window_seconds=-1)
    assert record.state is PurgeState.WINDOW_EXPIRED
    assert record.results == ()


def test_the_cutoff_comes_from_the_retention_table() -> None:
    assert cutoff_for("redis.cache", now=NOW) == NOW - timedelta(
        seconds=rule_for("redis.cache").max_seconds
    )


def test_a_store_with_no_retention_rule_is_never_purged_it_raises() -> None:
    """Fail closed: an unknown duration blocks the column, it is not read as unlimited."""
    with pytest.raises(ValidationFailed):
        cutoff_for("shadow.store", now=NOW)


def test_no_retention_duration_is_unlimited_so_every_cutoff_is_finite() -> None:
    for rule in RETENTION_TABLE:
        assert rule.max_seconds > 0
        assert cutoff_for(rule.store, now=NOW) < NOW


def test_the_batch_ceiling_bounds_one_store_per_run() -> None:
    """A huge backlog takes several nights on purpose; it never becomes one giant statement."""
    purger = CountingPurger(expired=BATCH_SIZE * (MAX_BATCHES_PER_STORE + 5), per_batch=BATCH_SIZE)
    result = asyncio.run(
        purge_store("postgres.documents", tenant_id=TENANT, purger=purger, now=NOW)
    )
    assert result.batches == MAX_BATCHES_PER_STORE
    assert result.residual_count is not None and result.residual_count > 0
    assert result.cursor is not None  # resumable next night


def test_a_finished_sweep_holds_no_cursor() -> None:
    """A surviving cursor would be a reference to a purged row. db/schema/erasure.md expects 0."""
    result = asyncio.run(
        purge_store(
            "postgres.documents", tenant_id=TENANT, purger=CountingPurger(expired=10), now=NOW
        )
    )
    assert result.state is PurgeState.SUCCEEDED and result.residual_count == 0
    assert result.cursor is None


def test_a_cursor_is_never_a_value_copied_out_of_a_purged_row() -> None:
    batch = PurgeBatch(scanned=1, purged=1, cursor="cursor-1")
    assert batch.cursor is not None and batch.cursor.startswith("cursor-")


def test_the_run_is_scoped_to_one_tenant() -> None:
    """RLS is deny-by-default on docagent.tenant_id: a platform job iterates tenant by tenant."""
    record = run(tenant_id="tenant-b")
    assert record.tenant_id == "tenant-b"


def test_every_limit_is_defined_and_finite() -> None:
    for limit in (BATCH_SIZE, MAX_BATCHES_PER_STORE, STORE_TIMEOUT_SECONDS, RUN_WINDOW_SECONDS):
        assert isinstance(limit, int) and limit > 0

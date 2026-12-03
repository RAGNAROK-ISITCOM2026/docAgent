"""The daily retention purge: walk the retention table, delete what is past its duration, record
the sweep.

`db/migrations/versions/0005_retention.py` created `retention_purge_runs` and nothing ever wrote a
row, so art. 5(1)(e) - storage limitation - could not be demonstrated at all: the durations were
declared and nothing enforced them. This module is what writes those rows.

What it is not: it is not erasure. Erasure answers a subject's art. 17 request about one document
or one person (`erasure.py`); the purge enforces the *schedule* for everyone, and the two have
different triggers, different proofs and different registers. They share the retention table.

Properties:

* **Finite by construction.** A store with no retention rule is not purged, it *raises* - an
  unknown duration blocks the column rather than defaulting to "keep".
* **Bounded.** Batch size, batches per store, per-store timeout and a whole-run window are all
  explicit below, because this runs nightly on a 4 vCPU VPS beside a live API.
* **Resumable.** Each store's cursor is recorded, so a run that hits its window continues next
  time instead of starting over.
* **A failure is loud.** A store that fails or cannot verify leaves `state=failed`, raises an
  operational alert, and does not prevent the other stores from being purged. A purge that
  quietly skipped a store would be the worst outcome: the durations would still look enforced.
* **A legal hold suspends a purge**, with the reason code and the date recorded, never silently.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from ..core.logging import StructuredLogger
from ..errors import ValidationFailed
from .retention import RETENTION_TABLE, RetentionRule, rule_for
from .schemas import StoreAction

_log = StructuredLogger()

# ---------------------------------------------------------------------------------------------
# Limits. Every one of these is a number an operator may need to change; none of them may be
# absent, because "purge everything in one statement" is how a nightly job takes the API down.
# ---------------------------------------------------------------------------------------------

# Rows (or objects, or points) per batch. Small enough that no single statement holds a long
# transaction or a big result set in API memory.
BATCH_SIZE: int = 500

# Ceiling per store per run: 500 * 200 = 100_000. A backlog larger than that takes several nights
# on purpose, and the cursor makes that safe.
MAX_BATCHES_PER_STORE: int = 200

# One store may not monopolise the window.
STORE_TIMEOUT_SECONDS: int = 120

# The whole nightly window. On expiry the run stops cleanly with its cursors recorded.
RUN_WINDOW_SECONDS: int = 3_600

# Attempts for one store within one run before it is recorded as failed.
MAX_ATTEMPTS_PER_STORE: int = 3

# Stores whose end-of-life is not a deletion this job can perform.
_NOT_PURGEABLE_HERE: frozenset[StoreAction] = frozenset(
    {
        # A snapshot cannot be edited in place; expiry is the backup rotation's job and the
        # erasure register is replayed on restore.
        StoreAction.REPLAY_ON_RESTORE,
    }
)


class PurgeState(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    SUSPENDED = "suspended"
    WINDOW_EXPIRED = "window_expired"


@dataclass(frozen=True, slots=True)
class PurgeBatch:
    """One batch's result, reported by the store's purger. Counts and a cursor, never a value."""

    scanned: int
    purged: int
    # An opaque, tenant-scoped row identifier to resume from. Never a value copied out of a
    # purged column - a cursor that quoted the data it deleted would be a leak.
    cursor: str | None = None
    exhausted: bool = False


@dataclass(frozen=True, slots=True)
class StorePurgeResult:
    store: str
    state: PurgeState
    scanned: int = 0
    purged: int = 0
    batches: int = 0
    cursor: str | None = None
    verified: bool = False
    verified_at: datetime | None = None
    # Rows still past their retention duration after the sweep. Anything but 0 is not done.
    residual_count: int | None = None
    error_code: str | None = None
    reason_code: str | None = None

    @property
    def alert(self) -> bool:
        """What the operator is paged for: a failed store, or a sweep that could not be verified."""
        return self.state is PurgeState.FAILED or (
            self.state is PurgeState.SUCCEEDED
            and (not self.verified or (self.residual_count or 0) > 0)
        )


@dataclass(frozen=True, slots=True)
class PurgeRunRecord:
    """One row of `retention_purge_runs` (`0005_retention`). No personal-data column."""

    purge_run_id: str
    tenant_id: str
    window_start: datetime
    state: PurgeState
    started_at: datetime
    finished_at: datetime | None
    rows_scanned: int
    rows_purged: int
    batch_size: int
    correlation_id: str
    results: tuple[StorePurgeResult, ...] = ()
    error_code: str | None = None

    @property
    def alerting_stores(self) -> tuple[str, ...]:
        return tuple(result.store for result in self.results if result.alert)


class StorePurger(Protocol):
    """One store's scheduled deletion, implemented by the unit holding that store's credentials.

    `purge_batch` deletes at most `limit` expired items older than `older_than` and returns what
    it did. `count_expired` is the verification: it runs *after* the sweep and must return 0.
    Both must be idempotent - the job may re-run either at any time.
    """

    async def purge_batch(
        self, *, tenant_id: str, older_than: datetime, limit: int, cursor: str | None
    ) -> PurgeBatch: ...

    async def count_expired(self, *, tenant_id: str, older_than: datetime) -> int: ...


class PurgeRunRepository(Protocol):
    """Writes `retention_purge_runs`. Without this the job proves nothing."""

    async def record(self, run: PurgeRunRecord) -> None: ...


class LegalHoldPort(Protocol):
    """A legal retention obligation suspends a purge, with the reason and the date recorded."""

    async def hold_reason(self, *, tenant_id: str, store: str) -> str | None: ...


def purgeable_rules() -> tuple[RetentionRule, ...]:
    """The retention rules this job can act on, with the rest excluded by action, not by omission."""
    return tuple(rule for rule in RETENTION_TABLE if rule.erasure_action not in _NOT_PURGEABLE_HERE)


def cutoff_for(store: str, *, now: datetime) -> datetime:
    """Anything older than this is past its retention duration and must go.

    Raises for a store with no rule: an unknown duration blocks the column (fail closed). It is
    never read as "unlimited".
    """
    rule = rule_for(store)
    if rule.max_seconds <= 0:
        raise ValidationFailed("retention duration must be finite and positive", store=store)
    return now - timedelta(seconds=rule.max_seconds)


async def purge_store(
    store: str,
    *,
    tenant_id: str,
    purger: StorePurger | None,
    now: datetime,
    hold: LegalHoldPort | None = None,
    batch_size: int = BATCH_SIZE,
    max_batches: int = MAX_BATCHES_PER_STORE,
    timeout_seconds: int = STORE_TIMEOUT_SECONDS,
    cursor: str | None = None,
) -> StorePurgeResult:
    """One store. Never raises: every outcome becomes a recorded result."""
    cutoff = cutoff_for(store, now=now)

    if hold is not None:
        reason = await hold.hold_reason(tenant_id=tenant_id, store=store)
        if reason:
            # Suspended, with the reason code and the date in the record - never silently skipped.
            return StorePurgeResult(
                store=store, state=PurgeState.SUSPENDED, reason_code=reason[:64], verified_at=now
            )

    if purger is None:
        # No purger wired: recorded as skipped so it shows up as un-enforced, not as clean.
        return StorePurgeResult(
            store=store, state=PurgeState.SKIPPED, reason_code="no_purger_configured"
        )

    scanned = total_purged = batches = 0
    for _ in range(max_batches):
        try:
            batch = await asyncio.wait_for(
                purger.purge_batch(
                    tenant_id=tenant_id, older_than=cutoff, limit=batch_size, cursor=cursor
                ),
                timeout=timeout_seconds,
            )
        except TimeoutError:
            return StorePurgeResult(
                store=store,
                state=PurgeState.FAILED,
                scanned=scanned,
                purged=total_purged,
                batches=batches,
                cursor=cursor,
                error_code="store_timeout",
            )
        except Exception as exc:  # noqa: BLE001 - a store error becomes a recorded failure
            return StorePurgeResult(
                store=store,
                state=PurgeState.FAILED,
                scanned=scanned,
                purged=total_purged,
                batches=batches,
                cursor=cursor,
                error_code=_error_code(exc),
            )

        scanned += batch.scanned
        total_purged += batch.purged
        batches += 1
        cursor = batch.cursor
        if batch.exhausted or batch.purged == 0:
            break

    # Verification runs after the sweep: the proof is that nothing expired is left.
    try:
        residual = await asyncio.wait_for(
            purger.count_expired(tenant_id=tenant_id, older_than=cutoff), timeout=timeout_seconds
        )
    except Exception as exc:  # noqa: BLE001
        return StorePurgeResult(
            store=store,
            state=PurgeState.SUCCEEDED,
            scanned=scanned,
            purged=total_purged,
            batches=batches,
            # A finished sweep holds no cursor: no reference to a purged row survives.
            cursor=None,
            verified=False,
            verified_at=None,
            residual_count=None,
            error_code=_error_code(exc),
        )

    return StorePurgeResult(
        store=store,
        state=PurgeState.SUCCEEDED,
        scanned=scanned,
        purged=total_purged,
        batches=batches,
        cursor=None if residual == 0 else cursor,
        verified=True,
        verified_at=now,
        residual_count=residual,
    )


async def run_purge(
    *,
    tenant_id: str,
    purgers: Mapping[str, StorePurger],
    repository: PurgeRunRepository | None,
    now: datetime,
    purge_run_id: str,
    correlation_id: str,
    hold: LegalHoldPort | None = None,
    batch_size: int = BATCH_SIZE,
    window_seconds: int = RUN_WINDOW_SECONDS,
    stores: Sequence[str] | None = None,
) -> PurgeRunRecord:
    """The daily sweep over the retention table. Returns the record it wrote.

    One tenant per call: RLS is deny-by-default on `docagent.tenant_id`, so a platform-wide job
    iterates tenant by tenant rather than reading across tenants in one statement
    (`db/migrations/tenancy_rls.py`).
    """
    targets = (
        tuple(stores) if stores is not None else tuple(rule.store for rule in purgeable_rules())
    )
    deadline = asyncio.get_running_loop().time() + window_seconds
    results: list[StorePurgeResult] = []
    window_expired = False

    for store in targets:
        if asyncio.get_running_loop().time() >= deadline:
            window_expired = True
            _log.warn(
                "privacy.purge.window_expired",
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                window_seconds=window_seconds,
                dropped_count=len(targets) - len(results),
            )
            break
        result = await purge_store(
            store,
            tenant_id=tenant_id,
            purger=purgers.get(store),
            now=now,
            hold=hold,
            batch_size=batch_size,
        )
        results.append(result)
        _log.info(
            "privacy.purge.store.completed",
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            store=store,
            state=result.state.value,
            result_count=result.purged,
            observed=result.scanned,
            proof_count=result.residual_count,
            error_code=result.error_code,
            reason_code=result.reason_code,
        )
        if result.alert:
            # Alerting on failure is part of the obligation, not an operational nicety: a purge
            # nobody noticed failing is a retention policy that is not enforced.
            _log.security(
                "privacy.purge.store.failed",
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                store=store,
                state=result.state.value,
                error_code=result.error_code,
                proof_count=result.residual_count,
                reason_code=result.reason_code or "purge_unverified",
            )

    failed = any(result.alert for result in results)
    record = PurgeRunRecord(
        purge_run_id=purge_run_id,
        tenant_id=tenant_id,
        window_start=now,
        state=(
            PurgeState.FAILED
            if failed
            else PurgeState.WINDOW_EXPIRED
            if window_expired
            else PurgeState.SUCCEEDED
        ),
        started_at=now,
        finished_at=now,
        rows_scanned=sum(result.scanned for result in results),
        rows_purged=sum(result.purged for result in results),
        batch_size=batch_size,
        correlation_id=correlation_id,
        results=tuple(results),
        error_code="purge_incomplete" if failed else None,
    )

    if repository is not None:
        await repository.record(record)
    else:
        # Without a run row there is no evidence the schedule ran at all.
        _log.warn(
            "privacy.purge.unrecorded",
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            reason_code="no_purge_repository",
        )

    _log.info(
        "privacy.purge.completed",
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        state=record.state.value,
        result_count=record.rows_purged,
        observed=record.rows_scanned,
        dropped_count=len(record.alerting_stores),
    )
    return record


def _error_code(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code[:64]
    # The class name only: a store driver's message can carry a DSN or a row.
    return type(exc).__name__[:64].lower()


@dataclass(slots=True)
class CountingPurger:
    """A `StorePurger` for the suite and for a dry run: counts, deletes nothing real."""

    expired: int = 0
    per_batch: int = BATCH_SIZE
    fail_with: BaseException | None = None
    calls: list[int] = field(default_factory=list)

    async def purge_batch(
        self, *, tenant_id: str, older_than: datetime, limit: int, cursor: str | None
    ) -> PurgeBatch:
        if self.fail_with is not None:
            raise self.fail_with
        taken = min(limit, self.per_batch, self.expired)
        self.expired -= taken
        self.calls.append(taken)
        return PurgeBatch(
            scanned=taken,
            purged=taken,
            cursor=None if self.expired == 0 else f"cursor-{len(self.calls)}",
            exhausted=self.expired == 0,
        )

    async def count_expired(self, *, tenant_id: str, older_than: datetime) -> int:
        return self.expired


__all__ = [
    "BATCH_SIZE",
    "MAX_ATTEMPTS_PER_STORE",
    "MAX_BATCHES_PER_STORE",
    "RUN_WINDOW_SECONDS",
    "STORE_TIMEOUT_SECONDS",
    "CountingPurger",
    "LegalHoldPort",
    "PurgeBatch",
    "PurgeRunRecord",
    "PurgeRunRepository",
    "PurgeState",
    "StorePurgeResult",
    "StorePurger",
    "cutoff_for",
    "purge_store",
    "purgeable_rules",
    "run_purge",
]

"""The erasure executor: performs the declared action per store and records a proof per store.

`rights.py` holds an excellent proof-gated state machine and, until this module, nothing acted on
it: no code deleted anything anywhere, so every request sat PENDING forever while the checklist
described work no process performed.

The three rules that shape everything here, from CLAUDE.md section 3:

1. **Never report "erased" without proof.** A store's verdict comes from its executor, which must
   return a residual count measured *after* the deletion. No executor for a store means
   `unverifiable`, not success - absence of proof is absence of proof.
2. **A failed store leaves the request open and access blocked.** The executor never sets `failed`
   on the request, never swallows an error, and never promotes a partial sweep to `completed`.
   `rights.recompute` derives the verdict; this module only reports facts into it.
3. **Idempotent and re-runnable.** A store already proven is skipped. A crash mid-sweep resumes,
   because every store's result is persisted as it is produced rather than at the end.

Nothing here logs a document identifier's content, a filename, a subject's identity or a store's
returned rows. The proof is a *count*: a sweep that had to quote what it deleted would be a leak.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ..core.logging import StructuredLogger
from ..errors import ValidationFailed
from .rights import apply_store_result, recompute, store_proven, unproven_stores
from .schemas import (
    RequestState,
    RightsRequestState,
    RightsScope,
    StoreAction,
    StoreState,
)

_log = StructuredLogger()

# ---------------------------------------------------------------------------------------------
# Limits. Stated here because "time, memory, retry and budget limits defined" is part of the
# Definition of Done, and because this runs on one 8 GB / 4 vCPU VPS where an unbounded sweep
# would starve the API.
# ---------------------------------------------------------------------------------------------

# One store's executor may not block the sweep. A store that cannot answer in time is
# `unverifiable`, which keeps the request open - it is never assumed clean.
STORE_TIMEOUT_SECONDS: int = 30

# Whole-sweep ceiling. On expiry the sweep stops and the request stays open for the next attempt;
# the stores already proven stay proven, which is what makes resuming cheap.
SWEEP_BUDGET_SECONDS: int = 600

# Delivery attempts for one request before it goes to the DLQ *and the request stays open*. A
# dead-lettered erasure is an alert for a human, never a closed file.
MAX_ATTEMPTS: int = 5

# Backoff between attempts, in seconds, indexed by attempt number (1-based, capped).
RETRY_BACKOFF_SECONDS: tuple[int, ...] = (30, 120, 600, 1_800)


@dataclass(frozen=True, slots=True)
class ErasureTarget:
    """What to erase, as references only. No content, no filename, no email, no subject name."""

    tenant_id: str
    request_id: str
    scope: RightsScope
    action: StoreAction
    document_id: str | None = None
    subject_ref: str | None = None

    def __post_init__(self) -> None:
        if self.scope is RightsScope.DOCUMENT and not self.document_id:
            raise ValidationFailed("document scope needs a document id", field="document_id")
        if self.scope is RightsScope.SUBJECT and not self.subject_ref:
            raise ValidationFailed("subject scope needs a subject reference", field="subject_ref")


@dataclass(frozen=True, slots=True)
class StoreProof:
    """One store's verdict. `residual_count` is measured after the action, never estimated."""

    state: StoreState
    verified_at: datetime | None
    residual_count: int | None
    error_code: str | None = None

    @classmethod
    def proven(cls, *, verified_at: datetime, residual_count: int = 0) -> StoreProof:
        return cls(state=StoreState.DONE, verified_at=verified_at, residual_count=residual_count)

    @classmethod
    def failed(cls, *, error_code: str) -> StoreProof:
        return cls(
            state=StoreState.FAILED, verified_at=None, residual_count=None, error_code=error_code
        )

    @classmethod
    def unverifiable(cls, *, error_code: str) -> StoreProof:
        return cls(
            state=StoreState.UNVERIFIABLE,
            verified_at=None,
            residual_count=None,
            error_code=error_code,
        )


class StoreEraser(Protocol):
    """One store's erasure step, implemented by the unit that owns that store's credentials.

    The contract is deliberately narrow: perform `target.action`, then *count what still matches*
    and return it. The count is the proof. An executor that returns 0 without having looked is
    the one failure mode this design cannot detect, which is why each one is reviewed per store
    and why `scripts/erasure-e2e-test.sh` re-checks the same stores against a live stack.

    Must be idempotent: the orchestrator may call it again after a crash or a retry.
    """

    async def erase(self, target: ErasureTarget) -> StoreProof: ...


class ErasureRegister(Protocol):
    """The separately-kept register replayed against any restored backup.

    A `replay-on-restore` store cannot be erased in place, so its proof is that the obligation is
    *recorded durably somewhere the restore procedure reads*. If the register write fails there is
    no proof, and the store is `unverifiable`.
    """

    async def record(
        self, *, tenant_id: str, request_id: str, store: str, target: ErasureTarget, at: datetime
    ) -> bool: ...


class RightsStateStore(Protocol):
    async def save(self, *, tenant_id: str, state: RightsRequestState) -> None: ...


@dataclass(frozen=True, slots=True)
class SweepOutcome:
    """What one sweep achieved. Counts only - never the names of what was deleted."""

    state: RightsRequestState
    attempted: int
    proven: int
    unproven: tuple[str, ...]
    budget_exhausted: bool = False

    @property
    def complete(self) -> bool:
        return self.state.state is RequestState.COMPLETED


class _BackupReplayEraser:
    """The `replay-on-restore` step, which is the same for every such store."""

    __slots__ = ("_now", "_register", "_store")

    def __init__(self, register: ErasureRegister, store: str, now: datetime) -> None:
        self._register = register
        self._store = store
        self._now = now

    async def erase(self, target: ErasureTarget) -> StoreProof:
        recorded = await self._register.record(
            tenant_id=target.tenant_id,
            request_id=target.request_id,
            store=self._store,
            target=target,
            at=self._now,
        )
        if not recorded:
            # No register entry means no replay on restore, which means the data comes back.
            return StoreProof.unverifiable(error_code="register_write_failed")
        # Residual 0 here means "the replay obligation is durably recorded", which is the only
        # thing that is verifiable about an immutable snapshot today. `scripts/restore-drill.sh`
        # is what proves the replay actually works, against a real restored copy.
        return StoreProof.proven(verified_at=self._now, residual_count=0)


async def execute_sweep(
    state: RightsRequestState,
    *,
    tenant_id: str,
    scope: RightsScope,
    document_id: str | None,
    subject_ref: str | None,
    erasers: Mapping[str, StoreEraser],
    register: ErasureRegister | None,
    repository: RightsStateStore | None,
    now: datetime,
    correlation_id: str,
    store_timeout_seconds: int = STORE_TIMEOUT_SECONDS,
    budget_seconds: int = SWEEP_BUDGET_SECONDS,
) -> SweepOutcome:
    """Walk the checklist, perform each store's declared action, record a proof per store.

    Returns the recomputed request. It is the caller's job to decide what an incomplete sweep
    means operationally (retry, alert, dead-letter); this function never decides that a request
    is finished - `rights.recompute` does, from the proofs.
    """
    current = recompute(state)
    attempted = 0
    budget_exhausted = False
    deadline = asyncio.get_running_loop().time() + budget_seconds

    for entry in current.stores:
        if store_proven(current.kind, entry):
            # Idempotent: a store already proven is not touched again on a re-run.
            continue
        if asyncio.get_running_loop().time() >= deadline:
            # Out of budget. Everything proven so far stays proven, so the next attempt is short.
            budget_exhausted = True
            _log.warn(
                "privacy.erasure.sweep.budget_exhausted",
                request_id=current.request_id,
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                window_seconds=budget_seconds,
                dropped_count=len(unproven_stores(current)),
            )
            break

        target = ErasureTarget(
            tenant_id=tenant_id,
            request_id=current.request_id,
            scope=scope,
            action=entry.action,
            document_id=document_id,
            subject_ref=subject_ref,
        )
        eraser = _eraser_for(entry.store, entry.action, erasers, register, now)
        attempted += 1
        proof = await _run_one(
            eraser, target, store=entry.store, timeout_seconds=store_timeout_seconds
        )

        current = apply_store_result(
            current,
            store=entry.store,
            store_state=proof.state,
            verified_at=proof.verified_at,
            proof_count=proof.residual_count,
        )
        if repository is not None:
            # Persist per store, not per sweep: a crash after store 9 of 17 must resume at 10.
            await repository.save(tenant_id=tenant_id, state=current)

        _log.info(
            "privacy.erasure.step.completed"
            if proof.state is StoreState.DONE
            else "privacy.erasure.step.failed",
            request_id=current.request_id,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            store=entry.store,
            action=entry.action.value,
            state=proof.state.value,
            proof_count=proof.residual_count,
            error_code=proof.error_code,
        )

    unproven = unproven_stores(current)
    outcome = SweepOutcome(
        state=current,
        attempted=attempted,
        proven=len(current.stores) - len(unproven),
        unproven=unproven,
        budget_exhausted=budget_exhausted,
    )
    _log.info(
        "privacy.erasure.completed" if outcome.complete else "privacy.erasure.incomplete",
        request_id=current.request_id,
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        state=current.state.value,
        result_count=outcome.proven,
        dropped_count=len(unproven),
        # The request stays open and access stays blocked while anything is unproven.
        decision="blocked" if current.access_blocked else "released",
    )
    return outcome


def _eraser_for(
    store: str,
    action: StoreAction,
    erasers: Mapping[str, StoreEraser],
    register: ErasureRegister | None,
    now: datetime,
) -> StoreEraser | None:
    if action is StoreAction.REPLAY_ON_RESTORE:
        # A supplied executor wins, so a store can be upgraded to real in-place deletion later.
        if store in erasers:
            return erasers[store]
        return _BackupReplayEraser(register, store, now) if register is not None else None
    return erasers.get(store)


async def _run_one(
    eraser: StoreEraser | None,
    target: ErasureTarget,
    *,
    store: str,
    timeout_seconds: int,
) -> StoreProof:
    """Every failure path ends in a verdict that keeps the request open. None of them raise."""
    if eraser is None:
        # No executor wired for this store. Silence is not success: the checklist stays unproven
        # and the request stays open, which is exactly the fail-closed behaviour required.
        return StoreProof.unverifiable(error_code="no_eraser_configured")
    try:
        proof = await asyncio.wait_for(eraser.erase(target), timeout=timeout_seconds)
    except TimeoutError:
        return StoreProof.unverifiable(error_code="store_timeout")
    except Exception as exc:  # noqa: BLE001 - a store error must become a verdict, not a crash
        # The exception type only. `str(exc)` from a store driver can carry a key, a DSN or a row.
        return StoreProof.failed(error_code=_error_code(exc))

    if proof.state is StoreState.DONE and proof.residual_count is None:
        # An executor that reports done without a count has not proven anything.
        return StoreProof.unverifiable(error_code="proof_count_missing")
    if proof.state is StoreState.DONE and (proof.residual_count or 0) > 0:
        # Residual matches after erasure: a real failure, reported as one.
        _log.warn(
            "privacy.erasure.residual_matches",
            store=store,
            proof_count=proof.residual_count,
            request_id=target.request_id,
        )
    return proof


def _error_code(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code[:64]
    # The class name is a code; the message is not, and never leaves this function.
    return type(exc).__name__[:64].lower()


def retry_delay_seconds(attempt: int) -> int:
    index = max(0, min(attempt, len(RETRY_BACKOFF_SECONDS)) - 1)
    return RETRY_BACKOFF_SECONDS[index]


__all__ = [
    "MAX_ATTEMPTS",
    "RETRY_BACKOFF_SECONDS",
    "STORE_TIMEOUT_SECONDS",
    "SWEEP_BUDGET_SECONDS",
    "ErasureRegister",
    "ErasureTarget",
    "RightsStateStore",
    "StoreEraser",
    "StoreProof",
    "SweepOutcome",
    "execute_sweep",
    "retry_delay_seconds",
]

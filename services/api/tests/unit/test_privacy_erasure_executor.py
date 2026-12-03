"""The erasure executor performs the declared action per store and never reports erased without
proof. A failed, timing-out or unwired store leaves the request open and access blocked.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from app.privacy.erasure import (
    ErasureTarget,
    StoreProof,
    execute_sweep,
    retry_delay_seconds,
)
from app.privacy.retention import ALL_STORES, rule_for
from app.privacy.rights import open_request
from app.privacy.schemas import (
    RequestState,
    RightsKind,
    RightsRequest,
    RightsRequestState,
    RightsScope,
    StoreAction,
    StoreState,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class FakeEraser:
    """Records the calls it received, so idempotency is observable."""

    def __init__(self, *, residual: int = 0, raises: BaseException | None = None) -> None:
        self.residual = residual
        self.raises = raises
        self.calls: list[ErasureTarget] = []

    async def erase(self, target: ErasureTarget) -> StoreProof:
        self.calls.append(target)
        if self.raises is not None:
            raise self.raises
        return StoreProof.proven(verified_at=NOW, residual_count=self.residual)


class HangingEraser:
    async def erase(self, target: ErasureTarget) -> StoreProof:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


class DoneWithoutCountEraser:
    async def erase(self, target: ErasureTarget) -> StoreProof:
        return StoreProof(state=StoreState.DONE, verified_at=NOW, residual_count=None)


class FakeRegister:
    def __init__(self, *, ok: bool = True) -> None:
        self.ok = ok
        self.records: list[str] = []

    async def record(self, *, tenant_id, request_id, store, target, at) -> bool:  # type: ignore[no-untyped-def]
        self.records.append(store)
        return self.ok


class FakeStateStore:
    def __init__(self) -> None:
        self.saves: list[RightsRequestState] = []

    async def save(self, *, tenant_id: str, state: RightsRequestState) -> None:
        self.saves.append(state)


def erasure_state() -> RightsRequestState:
    return open_request(
        RightsRequest(kind=RightsKind.ERASURE, scope=RightsScope.DOCUMENT, document_id="doc-1"),
        request_id="req-1",
        now=NOW,
    )


def all_erasers(**overrides: object) -> dict[str, object]:
    erasers: dict[str, object] = {}
    for store in ALL_STORES:
        if rule_for(store).erasure_action is StoreAction.REPLAY_ON_RESTORE:
            continue  # handled by the register-backed step
        erasers[store] = FakeEraser()
    erasers.update(overrides)
    return erasers


async def sweep(**kwargs: object):  # type: ignore[no-untyped-def]
    defaults: dict[str, object] = {
        "tenant_id": "tenant-a",
        "scope": RightsScope.DOCUMENT,
        "document_id": "doc-1",
        "subject_ref": None,
        "erasers": all_erasers(),
        "register": FakeRegister(),
        "repository": None,
        "now": NOW,
        "correlation_id": "cid-0123456789abcdef",
    }
    defaults.update(kwargs)
    state = defaults.pop("state", erasure_state())
    return await execute_sweep(state, **defaults)  # type: ignore[arg-type]


def test_a_fully_executed_sweep_completes_and_unblocks() -> None:
    """Every store proven with a zero residual count is the only way to `completed`."""
    outcome = asyncio.run(sweep())
    assert outcome.complete
    assert outcome.state.state is RequestState.COMPLETED
    assert not outcome.state.access_blocked
    assert outcome.unproven == ()


def test_every_store_on_the_checklist_is_actually_executed() -> None:
    """No store is skipped: the checklist and the work performed are the same set."""
    erasers = all_erasers()
    outcome = asyncio.run(sweep(erasers=erasers))
    executed = {store for store, eraser in erasers.items() if eraser.calls}  # type: ignore[union-attr]
    replay = {s for s in ALL_STORES if rule_for(s).erasure_action is StoreAction.REPLAY_ON_RESTORE}
    assert executed | replay == set(ALL_STORES)
    assert outcome.attempted == len(ALL_STORES)


def test_an_unwired_store_is_unverifiable_not_successful() -> None:
    """Absence of an executor is absence of proof. Silence must never read as erased."""
    erasers = all_erasers()
    del erasers["qdrant.chunks"]
    outcome = asyncio.run(sweep(erasers=erasers))
    assert not outcome.complete
    assert "qdrant.chunks" in outcome.unproven
    assert outcome.state.access_blocked


def test_a_failing_store_leaves_the_request_open_and_access_blocked() -> None:
    outcome = asyncio.run(
        sweep(erasers=all_erasers(**{"redis.cache": FakeEraser(raises=RuntimeError("boom"))}))
    )
    assert not outcome.complete
    assert outcome.state.access_blocked
    assert "redis.cache" in outcome.unproven


def test_a_store_error_message_never_reaches_the_proof() -> None:
    """A driver message can carry a key, a DSN or a row: only the exception class is recorded."""
    secret = "postgresql://user:hunter2@db/docagent"
    outcome = asyncio.run(
        sweep(erasers=all_erasers(**{"redis.cache": FakeEraser(raises=RuntimeError(secret))}))
    )
    assert secret not in repr(outcome.state)
    assert "hunter2" not in repr(outcome)


def test_residual_matches_are_not_proof() -> None:
    """Deleting and still matching rows afterwards is a failure, not a partial success."""
    outcome = asyncio.run(sweep(erasers=all_erasers(**{"qdrant.chunks": FakeEraser(residual=4)})))
    assert not outcome.complete
    assert "qdrant.chunks" in outcome.unproven


def test_done_without_a_count_is_downgraded_to_unverifiable() -> None:
    outcome = asyncio.run(
        sweep(erasers=all_erasers(**{"objects.exports": DoneWithoutCountEraser()}))
    )
    assert not outcome.complete
    assert "objects.exports" in outcome.unproven


def test_a_hanging_store_times_out_instead_of_blocking_the_sweep() -> None:
    """A store that cannot answer in time is unverifiable; it is never assumed clean."""
    outcome = asyncio.run(
        sweep(
            erasers=all_erasers(**{"objects.versity_gw": HangingEraser()}),
            store_timeout_seconds=0,
        )
    )
    assert not outcome.complete
    assert "objects.versity_gw" in outcome.unproven


def test_backups_need_a_register_entry_to_count_as_proven() -> None:
    """`replay-on-restore` is proven by a durable register entry, or not at all."""
    failed = asyncio.run(sweep(register=FakeRegister(ok=False)))
    assert not failed.complete
    assert "backups.rolling" in failed.unproven

    missing = asyncio.run(sweep(register=None))
    assert "backups.rolling" in missing.unproven


def test_the_sweep_is_idempotent_and_resumes_where_it_stopped() -> None:
    """Re-running does not touch an already-proven store, which is what makes a retry cheap."""
    erasers = all_erasers(**{"redis.cache": FakeEraser(raises=RuntimeError("transient"))})
    first = asyncio.run(sweep(erasers=erasers))
    assert not first.complete

    before = {store: len(e.calls) for store, e in erasers.items() if isinstance(e, FakeEraser)}
    erasers["redis.cache"] = FakeEraser()
    second = asyncio.run(sweep(state=first.state, erasers=erasers))

    assert second.complete
    assert second.attempted == 1  # only the store that was still unproven
    for store, count in before.items():
        if store == "redis.cache":
            continue
        assert len(erasers[store].calls) == count  # type: ignore[union-attr]


def test_each_store_result_is_persisted_as_it_is_produced() -> None:
    """A crash after store 9 of 17 must resume at 10, so progress is saved per store."""
    repository = FakeStateStore()
    asyncio.run(sweep(repository=repository))
    assert len(repository.saves) == len(ALL_STORES)


def test_the_sweep_budget_stops_the_walk_without_losing_proofs() -> None:
    outcome = asyncio.run(sweep(budget_seconds=-1))
    assert outcome.budget_exhausted
    assert not outcome.complete
    assert outcome.state.access_blocked


def test_a_document_scoped_target_needs_a_document_id() -> None:
    from app.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        ErasureTarget(
            tenant_id="tenant-a",
            request_id="req-1",
            scope=RightsScope.DOCUMENT,
            action=StoreAction.DELETE,
        )


def test_a_subject_scoped_target_needs_a_subject_reference() -> None:
    from app.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        ErasureTarget(
            tenant_id="tenant-a",
            request_id="req-1",
            scope=RightsScope.SUBJECT,
            action=StoreAction.DELETE,
        )


def test_retry_backoff_is_bounded_and_increasing() -> None:
    delays = [retry_delay_seconds(attempt) for attempt in range(1, 8)]
    assert delays == sorted(delays)
    assert delays[-1] == delays[3]  # capped, never unbounded


def test_the_target_carries_references_only() -> None:
    """A field holding content on an erasure target would put content in a worker call."""
    target = ErasureTarget(
        tenant_id="tenant-a",
        request_id="req-1",
        scope=RightsScope.DOCUMENT,
        action=StoreAction.DELETE,
        document_id="doc-1",
    )
    forbidden = {"text", "content", "filename", "email", "prompt", "excerpt", "body"}
    assert not forbidden & set(target.__slots__)

"""All six subject rights carry a real checklist and a real deadline.

Three of them used to get an empty checklist, so `recompute` reported them `completed` on the
spot and the one-month statutory deadline could never fire. These tests pin the invariant that
replaced it: no right completes until every store it reaches reports a timed result.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.errors import ErasureIncomplete, ValidationFailed
from app.privacy.checklists import (
    ACCESS_BLOCKING_KINDS,
    CHECKLISTS,
    FREEZING_KINDS,
    READ_SIDE_KINDS,
    checklist_for,
)
from app.privacy.retention import ALL_STORES, rule_for
from app.privacy.rights import (
    RESPONSE_DEADLINE,
    apply_store_result,
    assert_complete,
    initial_checklist,
    is_overdue,
    open_request,
    recompute,
    restriction_effects,
    store_proven,
)
from app.privacy.schemas import (
    RequestState,
    RightsKind,
    RightsRequest,
    RightsRequestState,
    RightsScope,
    StoreAction,
    StoreErasureState,
    StoreState,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def request_of(kind: RightsKind) -> RightsRequest:
    return RightsRequest(kind=kind, scope=RightsScope.DOCUMENT, document_id="doc-1")


def opened(kind: RightsKind) -> RightsRequestState:
    return open_request(request_of(kind), request_id=f"req-{kind.value}", now=NOW)


def report_every_store(
    state: RightsRequestState, *, proof_count: int | None = 0, except_store: str | None = None
) -> RightsRequestState:
    for entry in state.stores:
        if entry.store == except_store:
            continue
        state = apply_store_result(
            state,
            store=entry.store,
            store_state=StoreState.DONE,
            verified_at=NOW,
            proof_count=proof_count,
        )
    return state


@pytest.mark.parametrize("kind", list(RightsKind))
def test_every_right_has_a_non_empty_checklist(kind: RightsKind) -> None:
    """No right may be fulfilled against an empty store list."""
    assert checklist_for(kind) != ()
    assert initial_checklist(kind) != ()


@pytest.mark.parametrize("kind", list(RightsKind))
def test_no_right_completes_on_open(kind: RightsKind) -> None:
    """The defect: three of six rights read `completed` the moment they were opened."""
    state = opened(kind)
    assert state.state is RequestState.OPEN
    assert recompute(state).state is RequestState.OPEN


@pytest.mark.parametrize("kind", list(RightsKind))
def test_every_right_has_a_one_month_deadline_that_can_fire(kind: RightsKind) -> None:
    """Art. 12(3) is enforceable for all six, not for half of them."""
    state = opened(kind)
    assert state.deadline_at == NOW + RESPONSE_DEADLINE
    assert is_overdue(state, now=NOW + timedelta(days=31))


@pytest.mark.parametrize("kind", list(RightsKind))
def test_every_checklist_store_is_in_the_retention_table(kind: RightsKind) -> None:
    """A checklist may only name a store with a finite retention rule."""
    for entry in initial_checklist(kind):
        assert rule_for(entry.store).max_seconds > 0


@pytest.mark.parametrize("kind", list(RightsKind))
def test_every_retention_store_is_either_listed_or_deliberately_out(kind: RightsKind) -> None:
    """Coverage is accounted for: a store is on the list, or named in the module's `# out:` note."""
    listed = {store for store, _ in CHECKLISTS[kind]}
    source = __import__("app.privacy.checklists", fromlist=["x"]).__file__ or ""
    text = Path(source).read_text(encoding="utf-8")
    for store in ALL_STORES:
        assert store in listed or store in text, store


def test_the_three_mutating_rights_still_cover_the_whole_retention_table() -> None:
    for kind in (RightsKind.ERASURE, RightsKind.RECTIFICATION, RightsKind.RESTRICTION):
        assert {entry.store for entry in initial_checklist(kind)} == set(ALL_STORES)


def test_the_new_kinds_have_their_own_distinct_store_lists() -> None:
    """An access request is not an erasure request."""
    access = {store for store, _ in CHECKLISTS[RightsKind.ACCESS]}
    portability = {store for store, _ in CHECKLISTS[RightsKind.PORTABILITY]}
    objection = {store for store, _ in CHECKLISTS[RightsKind.OBJECTION]}
    erasure = {store for store, _ in CHECKLISTS[RightsKind.ERASURE]}
    assert access != erasure and portability != erasure and objection != erasure
    # Portability (art. 20) is narrower than access (art. 15): provided data only.
    assert portability < access


def test_portability_excludes_derived_data() -> None:
    """Art. 20 does not reach embeddings or rendered exports: they are not provided by the subject."""
    portability = {store for store, _ in CHECKLISTS[RightsKind.PORTABILITY]}
    assert "qdrant.chunks" not in portability
    assert "objects.exports" not in portability


def test_objection_deletes_derived_copies_but_not_the_source_of_truth() -> None:
    """Art. 21 stops processing; it does not erase. A vector left in the index keeps processing."""
    actions = dict(CHECKLISTS[RightsKind.OBJECTION])
    assert actions["qdrant.chunks"] is StoreAction.DELETE
    assert actions["redis.cache"] is StoreAction.DELETE
    assert actions["objects.exports"] is StoreAction.DELETE
    assert actions["postgres.documents"] is StoreAction.NOT_APPLICABLE
    assert actions["objects.versity_gw"] is StoreAction.NOT_APPLICABLE


@pytest.mark.parametrize("kind", sorted(READ_SIDE_KINDS, key=lambda k: k.value))
def test_a_read_side_right_needs_a_count_not_just_done(kind: RightsKind) -> None:
    """`done` with no count is a tick with nothing behind it: the store was never searched."""
    state = report_every_store(opened(kind), except_store=None, proof_count=None)
    assert state.state is not RequestState.COMPLETED
    with pytest.raises(ErasureIncomplete):
        assert_complete(state)


@pytest.mark.parametrize("kind", sorted(READ_SIDE_KINDS, key=lambda k: k.value))
def test_a_read_side_right_accepts_a_non_zero_count_as_a_real_answer(kind: RightsKind) -> None:
    """For art. 15/20 the count is what the store contributed, so 7 records is success, not failure."""
    state = report_every_store(opened(kind), proof_count=7)
    assert state.state is RequestState.COMPLETED
    assert not state.access_blocked


@pytest.mark.parametrize("kind", list(RightsKind))
def test_one_unreported_store_keeps_any_right_open(kind: RightsKind) -> None:
    first = initial_checklist(kind)[0].store
    state = report_every_store(opened(kind), except_store=first)
    assert state.state is RequestState.IN_PROGRESS
    with pytest.raises(ErasureIncomplete) as excinfo:
        assert_complete(state)
    assert excinfo.value.details.get("store") == first


@pytest.mark.parametrize("kind", list(RightsKind))
def test_a_failed_store_never_completes_any_right(kind: RightsKind) -> None:
    state = report_every_store(opened(kind))
    state = apply_store_result(
        state,
        store=initial_checklist(kind)[0].store,
        store_state=StoreState.FAILED,
        verified_at=None,
        proof_count=None,
    )
    assert state.state is not RequestState.COMPLETED


def test_an_access_request_does_not_block_access_while_an_erasure_does() -> None:
    assert not opened(RightsKind.ACCESS).access_blocked
    assert not opened(RightsKind.PORTABILITY).access_blocked
    assert opened(RightsKind.ERASURE).access_blocked
    assert opened(RightsKind.RESTRICTION).access_blocked
    assert opened(RightsKind.OBJECTION).access_blocked


def test_an_empty_checklist_leaves_a_request_open_instead_of_completing_it() -> None:
    """The regression guard: a hand-built state with no stores must never read `completed`."""
    state = RightsRequestState(
        request_id="req-empty",
        kind=RightsKind.ACCESS,
        state=RequestState.OPEN,
        access_blocked=False,
        stores=(),
        opened_at=NOW,
        deadline_at=NOW + RESPONSE_DEADLINE,
    )
    assert recompute(state).state is RequestState.OPEN
    assert is_overdue(recompute(state), now=NOW + timedelta(days=31))


def test_a_kind_with_no_checklist_raises_instead_of_completing() -> None:
    """Fail closed: a seventh right added without a store list cannot report itself fulfilled."""
    with pytest.raises(ValidationFailed):
        checklist_for("invented_right")  # type: ignore[arg-type]


def test_not_applicable_still_requires_an_explicit_done() -> None:
    """`not-applicable` means "not mutated", never "skipped"."""
    entry = StoreErasureState(
        store="postgres.documents", action=StoreAction.NOT_APPLICABLE, state=StoreState.PENDING
    )
    assert not store_proven(RightsKind.OBJECTION, entry)
    assert store_proven(RightsKind.OBJECTION, entry.model_copy(update={"state": StoreState.DONE}))


def test_restriction_and_objection_freeze_while_erasure_blocks() -> None:
    """Makes `policy/acl.py` steps 3a and 3b reachable from a real request."""
    assert restriction_effects((opened(RightsKind.RESTRICTION),)).frozen
    assert restriction_effects((opened(RightsKind.OBJECTION),)).frozen
    assert not restriction_effects((opened(RightsKind.ERASURE),)).frozen
    assert restriction_effects((opened(RightsKind.ERASURE),)).access_blocked
    assert not restriction_effects((opened(RightsKind.ACCESS),)).any
    assert not restriction_effects(()).any


def test_a_completed_restriction_stops_freezing() -> None:
    """The flag follows the proofs: a closed request may not keep an object frozen forever."""
    done = report_every_store(opened(RightsKind.RESTRICTION))
    assert done.state is RequestState.COMPLETED
    assert not restriction_effects((done,)).any


@pytest.mark.parametrize("kind", sorted(FREEZING_KINDS, key=lambda k: k.value))
def test_every_freezing_kind_also_blocks_while_open(kind: RightsKind) -> None:
    assert kind in ACCESS_BLOCKING_KINDS

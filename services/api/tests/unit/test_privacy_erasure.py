"""Erasure is never reported complete without per-store proof, and access stays blocked until it
is. "Done" without a verification timestamp and a zero residual count is not proof.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.errors import ErasureIncomplete, ValidationFailed
from app.privacy import ALL_STORES, RETENTION_TABLE
from app.privacy.retention import rule_for, validate_duration
from app.privacy.rights import (
    RESPONSE_DEADLINE,
    apply_store_result,
    assert_complete,
    is_overdue,
    open_request,
    recompute,
)
from app.privacy.schemas import (
    RequestState,
    RightsKind,
    RightsRequest,
    RightsRequestState,
    RightsScope,
    StoreState,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def erasure_request() -> RightsRequest:
    return RightsRequest(kind=RightsKind.ERASURE, scope=RightsScope.DOCUMENT, document_id="doc-1")


def opened() -> RightsRequestState:
    return open_request(erasure_request(), request_id="req-1", now=NOW)


def prove_all(
    state: RightsRequestState,
    *,
    except_store: str | None = None,
    store_state: StoreState = StoreState.DONE,
) -> RightsRequestState:
    for entry in state.stores:
        if entry.store == except_store:
            continue
        state = apply_store_result(
            state, store=entry.store, store_state=store_state, verified_at=NOW, proof_count=0
        )
    return state


def test_opening_blocks_access_immediately() -> None:
    state = opened()
    assert state.state is RequestState.OPEN and state.access_blocked


def test_the_checklist_covers_every_store_in_the_retention_table() -> None:
    assert {entry.store for entry in opened().stores} == set(ALL_STORES)


def test_one_pending_store_keeps_the_request_open() -> None:
    state = prove_all(opened(), except_store=ALL_STORES[0])
    assert state.state is RequestState.IN_PROGRESS and state.access_blocked


def test_all_stores_proven_completes_and_unblocks() -> None:
    state = prove_all(opened())
    assert state.state is RequestState.COMPLETED and not state.access_blocked


def test_done_without_a_proof_count_is_not_proof() -> None:
    state = prove_all(opened(), except_store="redis.cache")
    state = apply_store_result(
        state, store="redis.cache", store_state=StoreState.DONE, verified_at=NOW, proof_count=None
    )
    assert state.state is not RequestState.COMPLETED and state.access_blocked


def test_residual_matches_are_a_failure() -> None:
    state = prove_all(opened(), except_store="qdrant.chunks")
    state = apply_store_result(
        state, store="qdrant.chunks", store_state=StoreState.DONE, verified_at=NOW, proof_count=3
    )
    assert state.access_blocked and state.state is RequestState.IN_PROGRESS


def test_unverifiable_store_keeps_access_blocked() -> None:
    state = prove_all(opened(), except_store="backups.rolling")
    state = apply_store_result(
        state,
        store="backups.rolling",
        store_state=StoreState.UNVERIFIABLE,
        verified_at=None,
        proof_count=None,
    )
    assert state.access_blocked
    with pytest.raises(ErasureIncomplete) as excinfo:
        assert_complete(state)
    assert excinfo.value.code == "erasure_incomplete"


def test_failed_store_never_promotes_to_completed() -> None:
    state = prove_all(opened(), except_store="objects.versity_gw")
    state = apply_store_result(
        state,
        store="objects.versity_gw",
        store_state=StoreState.FAILED,
        verified_at=None,
        proof_count=None,
    )
    assert state.state is RequestState.IN_PROGRESS and state.access_blocked


def test_applying_the_same_result_twice_is_idempotent() -> None:
    state = prove_all(opened())
    again = apply_store_result(
        state, store=ALL_STORES[0], store_state=StoreState.DONE, verified_at=NOW, proof_count=0
    )
    assert again.state is state.state and again.stores == state.stores


def test_an_unknown_store_cannot_be_reported() -> None:
    with pytest.raises(ValidationFailed):
        apply_store_result(
            opened(),
            store="shadow.store",
            store_state=StoreState.DONE,
            verified_at=NOW,
            proof_count=0,
        )


def test_assert_complete_raises_without_naming_personal_data() -> None:
    with pytest.raises(ErasureIncomplete) as excinfo:
        assert_complete(opened())
    assert "doc-1" not in str(excinfo.value.details.get("store", ""))


def test_document_scope_requires_a_document_id() -> None:
    with pytest.raises(ValidationFailed):
        open_request(
            RightsRequest(kind=RightsKind.ERASURE, scope=RightsScope.DOCUMENT),
            request_id="req-1",
            now=NOW,
        )


def test_access_request_has_a_real_checklist_and_does_not_block_the_subject() -> None:
    """Art. 15 reaches real stores, and a read-only right never blocks the subject's own access."""
    state = open_request(
        RightsRequest(kind=RightsKind.ACCESS, scope=RightsScope.SUBJECT, subject_ref="subj-1"),
        request_id="req-2",
        now=NOW,
    )
    assert state.stores != ()
    assert state.state is RequestState.OPEN
    assert not state.access_blocked and not recompute(state).access_blocked


def test_deadline_is_one_month_and_overdue_is_detected() -> None:
    state = opened()
    assert state.deadline_at == NOW + RESPONSE_DEADLINE
    assert is_overdue(state, now=NOW + timedelta(days=31))


def test_no_retention_duration_is_unlimited() -> None:
    assert all(rule.max_seconds > 0 for rule in RETENTION_TABLE)
    with pytest.raises(ValidationFailed):
        validate_duration("redis.cache", None)


def test_retention_rejects_a_duration_over_the_policy_maximum() -> None:
    with pytest.raises(ValidationFailed):
        validate_duration("redis.cache", rule_for("redis.cache").max_seconds + 1)


def test_an_unknown_store_has_no_retention_rule() -> None:
    with pytest.raises(ValidationFailed):
        rule_for("shadow.store")

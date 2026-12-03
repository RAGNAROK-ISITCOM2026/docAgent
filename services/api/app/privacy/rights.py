"""Rights requests and the erasure checklist.

The rule this module exists to enforce: **a request stays open and access stays blocked until every
store reports done with proof.** "Done" alone is not proof — a store must also carry a verification
timestamp and a residual match count of zero. A failed or unverifiable store can never produce a
`completed` request, whatever the operator does next.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ..errors import ErasureIncomplete, ValidationFailed
from .retention import ALL_STORES, rule_for
from .schemas import (
    RequestState,
    RightsKind,
    RightsRequest,
    RightsRequestState,
    StoreErasureState,
    StoreState,
)

# Art. 12(3): one month, extendable by two if justified and announced.
RESPONSE_DEADLINE = timedelta(days=30)
EXTENDED_DEADLINE = timedelta(days=90)

# Kinds that must erase or freeze data across the stores; the others are read-side workflows.
_CHECKLIST_KINDS = frozenset({RightsKind.ERASURE, RightsKind.RECTIFICATION, RightsKind.RESTRICTION})


def initial_checklist(kind: RightsKind) -> tuple[StoreErasureState, ...]:
    """Every store in the retention table, pending. A store nobody listed cannot be proven."""
    if kind not in _CHECKLIST_KINDS:
        return ()
    return tuple(
        StoreErasureState(
            store=store, action=rule_for(store).erasure_action, state=StoreState.PENDING
        )
        for store in ALL_STORES
    )


def open_request(
    request: RightsRequest,
    *,
    request_id: str,
    now: datetime,
    extended: bool = False,
) -> RightsRequestState:
    if request.scope.value == "document" and not request.document_id:
        raise ValidationFailed("a document-scoped request needs a document id", field="document_id")
    if request.scope.value == "subject" and not request.subject_ref:
        raise ValidationFailed(
            "a subject-scoped request needs a subject reference", field="subject_ref"
        )

    stores = initial_checklist(request.kind)
    return RightsRequestState(
        request_id=request_id,
        kind=request.kind,
        state=RequestState.OPEN,
        # Access is blocked from the moment the request is opened, not when erasure starts.
        access_blocked=bool(stores),
        stores=stores,
        opened_at=now,
        deadline_at=now + (EXTENDED_DEADLINE if extended else RESPONSE_DEADLINE),
    )


def recompute(state: RightsRequestState) -> RightsRequestState:
    """Derive `state` and `access_blocked` from the per-store proofs. Never the other way round."""
    stores = state.stores
    if not stores:
        return state.model_copy(update={"state": RequestState.COMPLETED, "access_blocked": False})

    if all(store.proven for store in stores):
        return state.model_copy(update={"state": RequestState.COMPLETED, "access_blocked": False})

    any_progress = any(store.state is not StoreState.PENDING for store in stores)
    # Unverifiable and failed stores keep the request open; they never promote it to `failed`,
    # because `failed` would let an operator consider the matter closed.
    return state.model_copy(
        update={
            "state": RequestState.IN_PROGRESS if any_progress else RequestState.OPEN,
            "access_blocked": True,
        }
    )


def apply_store_result(
    state: RightsRequestState,
    *,
    store: str,
    store_state: StoreState,
    verified_at: datetime | None,
    proof_count: int | None,
) -> RightsRequestState:
    """Idempotent and re-runnable: re-reporting the same store result changes nothing."""
    if store not in {entry.store for entry in state.stores}:
        raise ValidationFailed("store is not on this request's checklist", store=store)
    updated = tuple(
        entry.model_copy(
            update={"state": store_state, "verified_at": verified_at, "proof_count": proof_count}
        )
        if entry.store == store
        else entry
        for entry in state.stores
    )
    return recompute(state.model_copy(update={"stores": updated}))


def assert_complete(state: RightsRequestState) -> RightsRequestState:
    """Called before any "erased" claim leaves the process."""
    recomputed = recompute(state)
    if recomputed.state is not RequestState.COMPLETED:
        unproven = tuple(entry.store for entry in recomputed.stores if not entry.proven)
        raise ErasureIncomplete(
            "erasure cannot be reported complete without per-store proof",
            request_id=recomputed.request_id,
            store=",".join(unproven)[:128],
            dropped_count=len(unproven),
        )
    return recomputed


def access_blocked_for(states: tuple[RightsRequestState, ...]) -> bool:
    """Any open erasure or restriction blocks access, regardless of ACL."""
    return any(state.access_blocked for state in states)


def is_overdue(state: RightsRequestState, *, now: datetime) -> bool:
    return (
        state.deadline_at is not None
        and now > state.deadline_at
        and (state.state is not RequestState.COMPLETED)
    )


__all__ = [
    "EXTENDED_DEADLINE",
    "RESPONSE_DEADLINE",
    "access_blocked_for",
    "apply_store_result",
    "assert_complete",
    "initial_checklist",
    "is_overdue",
    "open_request",
    "recompute",
]

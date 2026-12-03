"""Rights requests and the per-store checklist that governs them.

The rule this module exists to enforce: **a request stays open, and access stays blocked, until
every store on its checklist reports a result with proof.** "Done" alone is not proof - a store
must also carry a verification timestamp, and for a mutating right a residual match count of zero.
A failed or unverifiable store can never produce a `completed` request, whatever the operator does
next.

What each kind owes is in `checklists.py`, one list per right. There is no kind without a list: an
empty checklist leaves the request OPEN instead of completing it, because nothing was verified.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ..errors import ErasureIncomplete, ValidationFailed
from .checklists import (
    ACCESS_BLOCKING_KINDS,
    FREEZING_KINDS,
    READ_SIDE_KINDS,
    checklist_for,
)
from .schemas import (
    RequestState,
    RightsKind,
    RightsRequest,
    RightsRequestState,
    StoreAction,
    StoreErasureState,
    StoreState,
)

# Art. 12(3): one month, extendable by two if justified and announced.
RESPONSE_DEADLINE = timedelta(days=30)
EXTENDED_DEADLINE = timedelta(days=90)


def initial_checklist(kind: RightsKind) -> tuple[StoreErasureState, ...]:
    """Every store this right reaches, pending. A store nobody listed cannot be proven."""
    return tuple(
        StoreErasureState(store=store, action=action, state=StoreState.PENDING)
        for store, action in checklist_for(kind)
    )


def store_proven(kind: RightsKind, entry: StoreErasureState) -> bool:
    """Has this store discharged what this right owes it?

    The bar differs by right, and conflating the two was how a read-side request used to close
    with nothing behind it:

    * read-side (art. 15, 20) - no store is mutated, so a residual count of zero would be
      meaningless. The proof is a *timed search that states how much it returned*; a count of 0 is
      a legitimate answer ("nothing here"), a missing count is not an answer at all.
    * mutating (art. 16, 17, 18, 21) - the store must report zero residual matches at a known
      time. `not-applicable` means the store is not mutated by this right (a document frozen in
      place, an untouched journal), so `done` is the whole obligation.
    """
    if entry.state is not StoreState.DONE:
        return False
    if kind in READ_SIDE_KINDS:
        return entry.verified_at is not None and entry.proof_count is not None
    if entry.action is StoreAction.NOT_APPLICABLE:
        return True
    return entry.verified_at is not None and entry.proof_count == 0


@dataclass(frozen=True, slots=True)
class RestrictionEffects:
    """The two ACL flags an open request imposes, read by `policy.acl.with_privacy_flags`."""

    access_blocked: bool
    frozen: bool

    @property
    def any(self) -> bool:
        return self.access_blocked or self.frozen


NO_RESTRICTION = RestrictionEffects(access_blocked=False, frozen=False)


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

    return RightsRequestState(
        request_id=request_id,
        kind=request.kind,
        state=RequestState.OPEN,
        # Access is blocked from the moment the request is opened, not when erasure starts. An
        # art. 15 or art. 20 request never blocks the subject's own access: it only reads.
        access_blocked=request.kind in ACCESS_BLOCKING_KINDS,
        stores=initial_checklist(request.kind),
        opened_at=now,
        deadline_at=now + (EXTENDED_DEADLINE if extended else RESPONSE_DEADLINE),
    )


def recompute(state: RightsRequestState) -> RightsRequestState:
    """Derive `state` and `access_blocked` from the per-store proofs. Never the other way round."""
    stores = state.stores
    if not stores:
        # No checklist means nothing was verified. Reporting `completed` here is how three of the
        # six rights used to be fulfilled instantly; an empty request stays open instead.
        return state.model_copy(
            update={
                "state": RequestState.OPEN,
                "access_blocked": state.kind in ACCESS_BLOCKING_KINDS,
            }
        )

    if all(store_proven(state.kind, store) for store in stores):
        return state.model_copy(update={"state": RequestState.COMPLETED, "access_blocked": False})

    any_progress = any(store.state is not StoreState.PENDING for store in stores)
    # Unverifiable and failed stores keep the request open; they never promote it to `failed`,
    # because `failed` would let an operator consider the matter closed.
    return state.model_copy(
        update={
            "state": RequestState.IN_PROGRESS if any_progress else RequestState.OPEN,
            "access_blocked": state.kind in ACCESS_BLOCKING_KINDS,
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


def unproven_stores(state: RightsRequestState) -> tuple[str, ...]:
    return tuple(entry.store for entry in state.stores if not store_proven(state.kind, entry))


def assert_complete(state: RightsRequestState) -> RightsRequestState:
    """Called before any "erased" claim leaves the process."""
    recomputed = recompute(state)
    if recomputed.state is not RequestState.COMPLETED:
        unproven = unproven_stores(recomputed)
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


def restriction_effects(states: tuple[RightsRequestState, ...]) -> RestrictionEffects:
    """The ACL overlay an object's open requests impose.

    This is what makes `policy/acl.py` steps 3a and 3b reachable: an open art. 17 request blocks
    reads, an open art. 18 or art. 21 request freezes the object (no LLM, no RAG, no export). A
    `completed` request imposes nothing - `recompute` has already cleared its flag.
    """
    open_states = tuple(state for state in states if state.state is not RequestState.COMPLETED)
    return RestrictionEffects(
        access_blocked=any(state.access_blocked for state in open_states),
        frozen=any(state.kind in FREEZING_KINDS for state in open_states),
    )


def is_overdue(state: RightsRequestState, *, now: datetime) -> bool:
    return (
        state.deadline_at is not None
        and now > state.deadline_at
        and (state.state is not RequestState.COMPLETED)
    )


__all__ = [
    "EXTENDED_DEADLINE",
    "NO_RESTRICTION",
    "RESPONSE_DEADLINE",
    "RestrictionEffects",
    "access_blocked_for",
    "apply_store_result",
    "assert_complete",
    "initial_checklist",
    "is_overdue",
    "open_request",
    "recompute",
    "restriction_effects",
    "store_proven",
    "unproven_stores",
]

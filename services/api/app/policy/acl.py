"""The canonical tenant + ACL predicate.

Every read, retrieval, export and approval in the API plane goes through `evaluate()` **before** the
work, and through `postfilter()` again on the assembled result. One check is not enough: the first
one authorises the query, the second one proves that what the query actually returned is still
readable by this caller under the ACL version they were evaluated against.

The predicate fails closed in every branch: an unknown state, a stale ACL version, a missing grant
and a cross-tenant object all deny.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import StrEnum

from docagent_shared import RequestContext, Role, Sensitivity
from pydantic import BaseModel, ConfigDict, Field

from .decisions import Decision, Reason, allow, deny
from .permissions import FROZEN_DOCUMENT_FORBIDDEN, Action, actions_for


class ResourceState(StrEnum):
    QUARANTINED = "quarantined"
    SCANNING = "scanning"
    ACCEPTED = "accepted"
    EXTRACTING = "extracting"
    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"
    ERASED = "erased"


# States whose content may be read. Anything else is not readable, including any state added later
# that nobody thought to classify.
READABLE_STATES: frozenset[ResourceState] = frozenset(
    {
        ResourceState.ACCEPTED,
        ResourceState.EXTRACTING,
        ResourceState.READY,
        ResourceState.NEEDS_REVIEW,
    }
)


class AclRecord(BaseModel):
    """The authorization facts about one object. No content fields: this is never a document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    resource_id: str
    tenant_id: str
    corpus_id: str
    acl_version: str
    state: ResourceState = ResourceState.QUARANTINED
    sensitivity: Sensitivity = Sensitivity.SENSITIVE  # unknown sensitivity is Sensitive
    # Explicit grants: pseudonymous principal ids and role names, resolved by the ACL repository.
    principals: frozenset[str] = Field(default_factory=frozenset)
    roles_allowed: frozenset[Role] = Field(default_factory=frozenset)
    frozen: bool = False  # art. 18/21 restriction: no LLM, no RAG, no export
    access_blocked: bool = False  # an open erasure request blocks access until proven done
    rag_enabled: bool = False


def evaluate(context: RequestContext, record: AclRecord, action: Action) -> Decision:
    """The one predicate. Order matters: isolation first, then role, then object state, then grant."""
    # 1. Tenant isolation, before anything else can leak the object's existence.
    if str(record.tenant_id) != str(context.tenant_id):
        return deny(context, action, Reason.TENANT_MISMATCH)

    # 2. Role -> action, from the matrix. A role the client claimed never reaches here.
    if action not in actions_for(context.roles):
        return deny(context, action, Reason.ROLE_DENIED)

    # 3. Privacy gates come before the grant: an erasure in progress outranks any ACL entry.
    if record.state is ResourceState.ERASED:
        return deny(context, action, Reason.DOCUMENT_ERASED)
    if record.access_blocked:
        return deny(context, action, Reason.ACCESS_BLOCKED)
    if record.frozen and action in FROZEN_DOCUMENT_FORBIDDEN:
        return deny(context, action, Reason.DOCUMENT_FROZEN)
    if action in {Action.DOCUMENT_READ, Action.VERSION_LIST, Action.QA_ASK} and (
        record.state not in READABLE_STATES
    ):
        return deny(context, action, Reason.QUARANTINED)

    # 4. The caller's ACL snapshot must be the current one; a stale snapshot denies rather than
    #    gambling that the change was a widening.
    if record.acl_version != context.acl_version:
        return deny(context, action, Reason.ACL_VERSION_STALE)

    # 5. Corpus scope: the context is bound to one corpus, and a cross-corpus read is a denial.
    if record.corpus_id != context.corpus_id:
        return deny(context, action, Reason.CORPUS_DENIED)

    # 6. The explicit grant. Absence of a grant is a denial, never a default allow.
    if context.user_id in record.principals:
        return allow(context, action)
    if record.roles_allowed & context.roles:
        return allow(context, action)
    return deny(context, action, Reason.ACL_DENIED)


def with_privacy_flags(record: AclRecord, *, access_blocked: bool, frozen: bool) -> AclRecord:
    """Stamp an open rights request's effects onto the record *before* it is evaluated.

    `evaluate` steps 3a and 3b already refuse a blocked or a frozen object, but nothing used to
    set either flag, so both branches were unreachable and an art. 18 restriction blocked nothing.
    The values come from `privacy.rights.restriction_effects`.

    The overlay is monotonic: it only ever adds a restriction. A record that is already blocked
    stays blocked whatever the overlay says, because two independent sources of a denial must
    never be able to cancel each other out.
    """
    return record.model_copy(
        update={
            "access_blocked": record.access_blocked or access_blocked,
            "frozen": record.frozen or frozen,
        }
    )


def may(context: RequestContext, record: AclRecord, action: Action) -> bool:
    return evaluate(context, record, action).allow


def authorize(context: RequestContext, record: AclRecord, action: Action) -> Decision:
    decision = evaluate(context, record, action)
    decision.raise_if_denied()
    return decision


def postfilter(
    context: RequestContext, records: Iterable[AclRecord], action: Action
) -> tuple[tuple[AclRecord, ...], tuple[Decision, ...]]:
    """Re-check an assembled result set. Returns what may leave the process and every denial, so
    the caller can log the drop count without logging the objects."""
    kept: list[AclRecord] = []
    dropped: list[Decision] = []
    for record in records:
        decision = evaluate(context, record, action)
        if decision.allow:
            kept.append(record)
        else:
            dropped.append(decision)
    return tuple(kept), tuple(dropped)


def postfilter_ids(
    context: RequestContext, records: Sequence[AclRecord], action: Action
) -> tuple[str, ...]:
    kept, _ = postfilter(context, records, action)
    return tuple(record.resource_id for record in kept)


__all__ = [
    "READABLE_STATES",
    "AclRecord",
    "ResourceState",
    "authorize",
    "evaluate",
    "may",
    "postfilter",
    "postfilter_ids",
    "with_privacy_flags",
]

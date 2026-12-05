"""`privacy`'s public interface, including the two gates other modules call on every request.

`documents` asks whether a corpus may leave quarantine; `llm` asks which providers a sensitivity
level may reach. Both gates fail closed: an unknown document type has no legal basis, and an
unknown sensitivity is Sensitive, which means local-only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from docagent_shared import CorpusBlockedError, RequestContext, Sensitivity

from ..core.logging import StructuredLogger
from ..errors import NotFound
from ..policy import Action, Role, require_permission, require_roles, require_scoped
from .legal_basis import (
    CorpusDocumentTypePort,
    LegalBasisEntry,
    LegalBasisRegistry,
    Purpose,
    legal_basis_satisfied,
    resolve_basis,
    resolve_document_type,
)
from .rights import (
    RestrictionEffects,
    assert_complete,
    open_request,
    recompute,
    restriction_effects,
)
from .schemas import RightsRequest, RightsRequestState

_log = StructuredLogger()


class RightsRepository(Protocol):
    async def get(self, *, filters: Mapping[str, Any]) -> RightsRequestState | None: ...

    async def list(self, *, filters: Mapping[str, Any]) -> Sequence[RightsRequestState]: ...

    async def save(self, *, tenant_id: str, state: RightsRequestState) -> None: ...


class RightsRepositoryUnavailable(RuntimeError):
    """The rights register could not be read; callers must refuse the ACL check."""


async def assert_basis_present(
    registry: LegalBasisRegistry, *, tenant_id: str, document_type: str
) -> None:
    """No legal basis and purpose -> the corpus stays blocked in quarantine.

    The coarse half of the gate: has this tenant registered *anything* for this document type?
    `assert_upload_allowed` calls it first so a tenant that has registered nothing is refused with
    `no_legal_basis` rather than with the narrower "that reference does not resolve".
    """
    if not await registry.has_basis(tenant_id, document_type):
        _log.security("privacy.access.blocked", reason_code="no_legal_basis", kind=document_type)
        raise CorpusBlockedError(
            "no legal basis and purpose registered for this document type",
            tenant_id=tenant_id,
            reason_code="no_legal_basis",
        )


async def assert_upload_allowed(
    registry: LegalBasisRegistry,
    *,
    tenant_id: str,
    document_type: str,
    basis_ref: str | None,
    purpose: Purpose = Purpose.ANALYSIS,
    now: datetime,
) -> LegalBasisEntry:
    """**The corpus gate.** Call this on the upload path before a document leaves quarantine.

    Two questions, both fail-closed: does this tenant have a registered basis for this document
    type at all, and does the reference the uploader quoted resolve to an active entry covering
    this purpose? Raises `corpus_blocked` otherwise, which is what "no legal basis and purpose ->
    corpus blocked" means when it is in force rather than written down.

    `documents.quarantine.evaluate_gate` wants a boolean instead of an exception; use
    `legal_basis_present` below for that call site.
    """
    await assert_basis_present(registry, tenant_id=tenant_id, document_type=document_type)
    return await resolve_basis(
        registry,
        tenant_id=tenant_id,
        document_type=document_type,
        basis_ref=basis_ref,
        purpose=purpose,
        now=now,
    )


async def legal_basis_present(
    registry: LegalBasisRegistry,
    *,
    tenant_id: str,
    document_type: str,
    basis_ref: str | None,
    purpose: Purpose = Purpose.ANALYSIS,
    now: datetime,
) -> bool:
    """Replaces `legal_basis_present=bool(legal_basis_ref)` in `documents/router.py`.

    Same shape as the boolean it replaces, so the call site stays one argument wide - but the
    answer now comes from the register instead of from the client.
    """
    return await legal_basis_satisfied(
        registry,
        tenant_id=tenant_id,
        document_type=document_type,
        basis_ref=basis_ref,
        purpose=purpose,
        now=now,
    )


async def corpus_upload_allowed(
    registry: LegalBasisRegistry,
    corpus_types: CorpusDocumentTypePort,
    *,
    tenant_id: str,
    corpus_id: str,
    basis_ref: str | None,
    purpose: Purpose = Purpose.ANALYSIS,
    now: datetime,
) -> LegalBasisEntry:
    """**The corpus gate for the upload route** — one call, `corpus_id` in, blocked or allowed out.

    Resolves the corpus to its document type server-side (the client never selects the basis that
    gates it), then runs the full gate. Raises `corpus_blocked` on any failure.
    """
    document_type = await resolve_document_type(
        corpus_types, tenant_id=tenant_id, corpus_id=corpus_id
    )
    return await assert_upload_allowed(
        registry,
        tenant_id=tenant_id,
        document_type=document_type,
        basis_ref=basis_ref,
        purpose=purpose,
        now=now,
    )


async def corpus_legal_basis_present(
    registry: LegalBasisRegistry,
    corpus_types: CorpusDocumentTypePort,
    *,
    tenant_id: str,
    corpus_id: str,
    basis_ref: str | None,
    purpose: Purpose = Purpose.ANALYSIS,
    now: datetime,
) -> bool:
    """The boolean form, for `documents.quarantine.evaluate_gate`'s `legal_basis_present`.

    Drop-in replacement for `bool(legal_basis_ref)` in `documents/router.py`: one await, one
    boolean, and the answer now comes from the register instead of from the uploader.
    """
    try:
        await corpus_upload_allowed(
            registry,
            corpus_types,
            tenant_id=tenant_id,
            corpus_id=corpus_id,
            basis_ref=basis_ref,
            purpose=purpose,
            now=now,
        )
    except CorpusBlockedError:
        return False
    return True


async def restriction_for_object(
    *,
    tenant_id: str,
    document_id: str,
    repository: RightsRepository,
) -> RestrictionEffects:
    """The ACL overlay for one object, derived from its open rights requests.

    `policy.acl` honours `access_blocked` and `frozen`; this is where the values come from. Pass
    the result to `policy.acl.with_privacy_flags` when an `AclRecord` is assembled, or the art. 18
    restriction is a flag nobody sets.
    """
    states = await repository.list(filters={"tenant_id": tenant_id, "document_id": document_id})
    return restriction_effects(tuple(states))


def allowed_provider_scope(sensitivity: object, *, external_authorised: bool) -> str:
    """Sensitive content is local-only unless a logged `tenant_admin` decision says otherwise."""
    resolved = Sensitivity.resolve(sensitivity)
    if resolved is Sensitivity.SENSITIVE and not external_authorised:
        return "local"
    return "activated"


async def open_rights_request(
    context: RequestContext,
    request: RightsRequest,
    *,
    repository: RightsRepository,
    request_id: str,
    now: datetime,
) -> RightsRequestState:
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.PRIVACY_REQUEST_OPEN)

    state = open_request(request, request_id=request_id, now=now)
    save_request = getattr(repository, "save_request", None)
    if save_request is None:
        await repository.save(tenant_id=str(context.tenant_id), state=state)
    else:
        await save_request(
            tenant_id=str(context.tenant_id),
            state=state,
            document_id=request.document_id,
            scope=request.scope.value,
            subject_ref=request.subject_ref,
            correlation_id=context.correlation_id,
        )
    _log.info(
        "privacy.request.opened",
        request_id=request_id,
        kind=request.kind.value,
        state=state.state.value,
        store="checklist",
        dropped_count=len(state.stores),
    )
    return state


async def read_rights_request(
    context: RequestContext, request_id: str, *, repository: RightsRepository
) -> RightsRequestState:
    require_permission(context, Action.PRIVACY_REQUEST_READ)
    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "request_id": request_id}, context=context
    )
    state = await repository.get(filters=filters)
    if state is None:
        # Same rule as documents: a request in another tenant does not exist here.
        raise NotFound("rights request not found", request_id=request_id)
    return recompute(state)


async def list_rights_requests(
    context: RequestContext, *, repository: RightsRepository
) -> tuple[RightsRequestState, ...]:
    require_permission(context, Action.PRIVACY_REQUEST_READ)
    filters = require_scoped({"tenant_id": str(context.tenant_id)}, context=context)
    return tuple(recompute(state) for state in await repository.list(filters=filters))


async def close_if_proven(
    context: RequestContext, state: RightsRequestState, *, repository: RightsRepository
) -> RightsRequestState:
    """Raises `erasure_incomplete` unless every store proved erasure; never reports a guess."""
    closed = assert_complete(state)
    await repository.save(tenant_id=str(context.tenant_id), state=closed)
    _log.info("privacy.erasure.completed", request_id=closed.request_id, proof_count=0)
    return closed


__all__ = [
    "CorpusDocumentTypePort",
    "LegalBasisRegistry",
    "Purpose",
    "RightsRepository",
    "RightsRepositoryUnavailable",
    "allowed_provider_scope",
    "assert_basis_present",
    "assert_upload_allowed",
    "close_if_proven",
    "corpus_legal_basis_present",
    "corpus_upload_allowed",
    "legal_basis_present",
    "list_rights_requests",
    "open_rights_request",
    "read_rights_request",
    "restriction_for_object",
]

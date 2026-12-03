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
from .rights import assert_complete, open_request, recompute
from .schemas import RightsRequest, RightsRequestState

_log = StructuredLogger()


class RightsRepository(Protocol):
    async def get(self, *, filters: Mapping[str, Any]) -> RightsRequestState | None: ...

    async def list(self, *, filters: Mapping[str, Any]) -> Sequence[RightsRequestState]: ...

    async def save(self, *, tenant_id: str, state: RightsRequestState) -> None: ...


class LegalBasisRegistry(Protocol):
    def has_basis(self, tenant_id: str, document_type: str) -> bool: ...


def assert_basis_present(
    registry: LegalBasisRegistry, *, tenant_id: str, document_type: str
) -> None:
    """No legal basis and purpose -> the corpus stays blocked in quarantine."""
    if not registry.has_basis(tenant_id, document_type):
        _log.security("privacy.access.blocked", reason_code="no_legal_basis", kind=document_type)
        raise CorpusBlockedError(
            "no legal basis and purpose registered for this document type",
            tenant_id=tenant_id,
            reason_code="no_legal_basis",
        )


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
    await repository.save(tenant_id=str(context.tenant_id), state=state)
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
    "LegalBasisRegistry",
    "RightsRepository",
    "allowed_provider_scope",
    "assert_basis_present",
    "close_if_proven",
    "list_rights_requests",
    "open_rights_request",
    "read_rights_request",
]

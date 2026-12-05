"""`/api/v1/privacy` routes for rights requests and legal-basis administration.

Rights-request responses are derived from the per-store checklist by `rights.recompute`, so a
request can never read as `completed` unless every store proved erasure.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from pydantic import StringConstraints

from ..core.deps import (
    ContextDep,
    IdempotencyKeyDep,
    get_legal_basis_registry,
    get_rights_repository,
)
from ..core.logging import StructuredLogger
from ..errors import NotFound
from ..policy import Action, Role, require_permission, require_roles
from . import service
from .legal_basis import LegalBasisRegistry
from .schemas import LegalBasisRecord, LegalBasisRegistration, RightsRequest, RightsRequestState

router = APIRouter(prefix="/privacy", tags=["privacy"])
_log = StructuredLogger()

DocumentType = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")]
BasisRef = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


def _authorize_legal_basis(context: Any) -> None:
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.ACL_ADMIN)


@router.post(
    "/rights-requests",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RightsRequestState,
    summary="Open a data-subject rights request",
)
async def open_request(
    context: ContextDep,
    request: RightsRequest,
    idempotency_key: IdempotencyKeyDep,
    repository: Annotated[object, Depends(get_rights_repository)],
) -> RightsRequestState:
    return await service.open_rights_request(
        context,
        request,
        repository=repository,  # type: ignore[arg-type]
        request_id=f"req-{uuid.uuid4().hex}",
        now=datetime.now(UTC),
    )


@router.get(
    "/rights-requests",
    response_model=list[RightsRequestState],
    summary="List rights requests and their per-store progress",
)
async def list_requests(
    context: ContextDep,
    repository: Annotated[object, Depends(get_rights_repository)],
) -> list[RightsRequestState]:
    return list(await service.list_rights_requests(context, repository=repository))  # type: ignore[arg-type]


@router.get(
    "/rights-requests/{request_id}",
    response_model=RightsRequestState,
    summary="One request, with the per-store erasure checklist",
)
async def read_request(
    context: ContextDep,
    request_id: str,
    repository: Annotated[object, Depends(get_rights_repository)],
) -> RightsRequestState:
    return await service.read_rights_request(context, request_id, repository=repository)  # type: ignore[arg-type]


@router.get(
    "/legal-basis/{document_type}/{basis_ref}",
    response_model=LegalBasisRecord,
    summary="Read one tenant legal-basis register entry",
    responses={404: {"description": "No entry is registered for this tenant"}},
)
async def read_legal_basis(
    context: ContextDep,
    document_type: DocumentType,
    basis_ref: BasisRef,
    registry: Annotated[LegalBasisRegistry, Depends(get_legal_basis_registry)],
) -> LegalBasisRecord:
    _authorize_legal_basis(context)
    entry = await registry.entry_for_admin(
        tenant_id=str(context.tenant_id),
        document_type=document_type,
        basis_ref=basis_ref,
        actor_external_subject=context.user_id,
    )
    if entry is None:
        raise NotFound("no such registered legal basis")
    return LegalBasisRecord.from_entry(entry)


@router.put(
    "/legal-basis/{document_type}/{basis_ref}",
    response_model=LegalBasisRecord,
    summary="Record an immutable tenant legal-basis decision",
)
async def register_legal_basis(
    context: ContextDep,
    document_type: DocumentType,
    basis_ref: BasisRef,
    body: LegalBasisRegistration,
    registry: Annotated[LegalBasisRegistry, Depends(get_legal_basis_registry)],
) -> LegalBasisRecord:
    _authorize_legal_basis(context)
    entry = await registry.register_entry(
        tenant_id=str(context.tenant_id),
        document_type=document_type,
        basis_ref=basis_ref,
        basis=body.basis,
        purposes=frozenset(body.purposes),
        consent_proof_ref=body.consent_proof_ref,
        art14_notice_ref=body.art14_notice_ref,
        actor_external_subject=context.user_id,
    )
    _log.security(
        "privacy.legal_basis.registered",
        tenant_id=str(context.tenant_id),
        kind=document_type,
        reason_code="basis_registered",
    )
    return LegalBasisRecord.from_entry(entry)


@router.delete(
    "/legal-basis/{document_type}/{basis_ref}",
    response_model=LegalBasisRecord,
    summary="Withdraw a legal-basis entry",
    responses={404: {"description": "No entry is registered for this tenant"}},
)
async def withdraw_legal_basis(
    context: ContextDep,
    document_type: DocumentType,
    basis_ref: BasisRef,
    registry: Annotated[LegalBasisRegistry, Depends(get_legal_basis_registry)],
) -> LegalBasisRecord:
    _authorize_legal_basis(context)
    entry = await registry.withdraw_entry(
        tenant_id=str(context.tenant_id),
        document_type=document_type,
        basis_ref=basis_ref,
        actor_external_subject=context.user_id,
    )
    _log.security(
        "privacy.legal_basis.withdrawn",
        tenant_id=str(context.tenant_id),
        kind=document_type,
        reason_code="basis_withdrawn",
    )
    return LegalBasisRecord.from_entry(entry)

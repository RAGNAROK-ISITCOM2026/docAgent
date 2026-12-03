"""`/api/v1/privacy/rights-requests` routes.

Every response is derived from the per-store checklist by `rights.recompute`, so a request can
never read as `completed` unless every store proved erasure.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, status

from ..core.deps import ContextDep, IdempotencyKeyDep, get_rights_repository
from . import service
from .schemas import RightsRequest, RightsRequestState

router = APIRouter(prefix="/privacy", tags=["privacy"])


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

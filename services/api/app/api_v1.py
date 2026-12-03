"""`/api/v1` aggregation. The version is pinned in exactly one place: `app.API_PREFIX`.

The run and report read routes live here rather than in a module, because they read state the
workers own and need nothing but the run's ACL. A breaking change to any route below means a new
version prefix, never a redefinition of this one.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from . import API_PREFIX
from .core.deps import ContextDep, get_adapter
from .documents.router import router as documents_router
from .errors import NotFound
from .jobs.router import router as jobs_router
from .jobs.schemas import Report, ReviewDecision, Run
from .llm.router import router as admin_router
from .policy import Action, Role, require_permission, require_roles
from .privacy.router import router as privacy_router
from .realtime.authorization import (
    Command,
    assert_review_satisfied,
    authorize_command,
    authorize_subscribe,
)
from .realtime.ws_router import _run_access
from .realtime.ws_router import router as realtime_router

router = APIRouter(prefix=API_PREFIX)


@router.get("/runs/{run_id}", response_model=Run, tags=["runs"], summary="Run state")
async def read_run(
    request: Request,
    context: ContextDep,
    run_id: str,
    repository: Annotated[Any, Depends(lambda request: get_adapter(request, "run_repository"))],
) -> Run:
    require_permission(context, Action.RUN_READ)
    # ACL before the read: the run's documents must be readable by this caller.
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)
    run = await repository.get(filters={"tenant_id": str(context.tenant_id), "run_id": run_id})
    if not isinstance(run, Run):
        raise NotFound("run not found", run_id=run_id)
    return run


@router.post(
    "/runs/{run_id}/review",
    response_model=Run,
    tags=["runs"],
    summary="Record a human review decision",
)
async def review_run(
    request: Request,
    context: ContextDep,
    run_id: str,
    body: ReviewDecision,
    repository: Annotated[Any, Depends(lambda request: get_adapter(request, "run_repository"))],
) -> Run:
    # Reviewer role and the run ACL are both re-checked at the moment of approval.
    require_roles(context, Role.REVIEWER, Role.TENANT_ADMIN)
    access = await _run_access(request.app, context, run_id)
    authorize_command(context, access, Command.APPROVE)
    run = await repository.record_review(
        filters={"tenant_id": str(context.tenant_id), "run_id": run_id},
        decision=body.decision.value,
        reason_key=body.reason_key,
        note=body.note,  # stored, never logged
    )
    if not isinstance(run, Run):
        raise NotFound("run not found", run_id=run_id)
    return run


@router.get("/reports/{run_id}", response_model=Report, tags=["reports"], summary="The report")
async def read_report(
    request: Request,
    context: ContextDep,
    run_id: str,
    repository: Annotated[Any, Depends(lambda request: get_adapter(request, "report_repository"))],
) -> Report:
    require_permission(context, Action.REPORT_READ)
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)
    assert_review_satisfied(access, human_decision_recorded=True)
    report = await repository.get(filters={"tenant_id": str(context.tenant_id), "run_id": run_id})
    if not isinstance(report, Report):
        raise NotFound("report not found", run_id=run_id)
    return report


router.include_router(documents_router)
router.include_router(jobs_router)
router.include_router(realtime_router)
router.include_router(privacy_router)
router.include_router(admin_router)

__all__ = ["router"]

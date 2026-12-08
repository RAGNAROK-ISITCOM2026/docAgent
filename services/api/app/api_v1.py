"""`/api/v1` aggregation. The version is pinned in exactly one place: `app.API_PREFIX`.

The run and report read routes live here rather than in a module, because they read state the
workers own and need nothing but the run's ACL. A breaking change to any route below means a new
version prefix, never a redefinition of this one.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from . import API_PREFIX
from .assistant.router import router as assistant_router
from .core.deps import ContextDep, get_adapter, get_run_repository
from .documents.corpora import router as corpora_router
from .documents.router import router as documents_router
from .errors import NotFound
from .jobs.exports import router as exports_router
from .jobs.findings import router as findings_router
from .jobs.patches import router as patches_router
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


def _report_repository(request: Request) -> Any:
    """A named function with an ANNOTATED `request`, not `Depends(lambda request: ...)`.

    The lambda form was a live defect, measured against the mounted app: FastAPI inspects the
    dependency's signature, finds `request` carrying no annotation, and resolves it as a required
    QUERY parameter named `request`. `GET /reports/{run_id}` therefore answered
    `422 validation_failed {"field": "request"}` to every caller, with no way to satisfy it — the
    same shape of defect as handoff W7-1. `test_every_route_answers.py` passed throughout because
    its one assertion is "not a 500".
    """
    return get_adapter(request, "report_repository")


@router.get("/runs/{run_id}", response_model=Run, tags=["runs"], summary="Run state")
async def read_run(
    request: Request,
    context: ContextDep,
    run_id: str,
    repository: Annotated[Any, Depends(get_run_repository)],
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
    repository: Annotated[Any, Depends(get_run_repository)],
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
        # From the authenticated context, never the body: a decision is attributed to the caller.
        reviewed_by=context.user_id,
    )
    if not isinstance(run, Run):
        raise NotFound("run not found", run_id=run_id)
    return run


@router.get("/reports/{run_id}", response_model=Report, tags=["reports"], summary="The report")
async def read_report(
    request: Request,
    context: ContextDep,
    run_id: str,
    repository: Annotated[Any, Depends(_report_repository)],
    runs: Annotated[Any, Depends(get_run_repository)],
) -> Report:
    require_permission(context, Action.REPORT_READ)
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)
    # `human_decision_recorded=True` was hardcoded here, which made `assert_review_satisfied`
    # unable to raise: the one gate CLAUDE.md section 2 says nothing may remove was inert on the
    # route it guards. It is now read from the run, where `record_review` writes it — a run that
    # still requires a review has not had one recorded, and the report is refused with
    # `review_required` until it does.
    #
    # An ABSENT run row counts as "no decision recorded", not as "no requirement": the run exists
    # (`_run_access` answered, or this line is unreachable), so a repository that cannot produce
    # it is a repository that cannot prove a review happened. Fail closed.
    run = await runs.get(filters={"tenant_id": str(context.tenant_id), "run_id": run_id})
    recorded = isinstance(run, Run) and not run.review_required
    assert_review_satisfied(access, human_decision_recorded=recorded)
    report = await repository.get(filters={"tenant_id": str(context.tenant_id), "run_id": run_id})
    if not isinstance(report, Report):
        raise NotFound("report not found", run_id=run_id)
    return report


router.include_router(documents_router)
router.include_router(jobs_router)
# The run-scoped reads a worker produced (findings, analysis) and the human decisions recorded
# against a report (patch, restore, history). Both live under `jobs/` because they are run state,
# and both are mounted here for the same reason the run and report reads are declared in this
# file: they need the run's ACL and nothing else.
router.include_router(findings_router)
router.include_router(patches_router)
router.include_router(exports_router)
router.include_router(corpora_router)
router.include_router(realtime_router)
router.include_router(privacy_router)
router.include_router(admin_router)
router.include_router(assistant_router)

__all__ = ["router"]

"""`/api/v1/jobs` and `/api/v1/exports`: the two routes that turn a request into durable work.

Both require an `Idempotency-Key`: a retried POST must return the first answer, not queue a second
job. Nothing long happens here — the handler validates, authorizes, records and publishes.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from ..core.deps import (
    ContextDep,
    IdempotencyKeyDep,
    QuotaDep,
    get_idempotency_store,
    get_job_repository,
    get_publisher,
    get_queue_depth,
    get_settings,
)
from ..core.settings import Settings
from ..errors import NotFound
from ..policy import Action, require_permission
from . import service
from .idempotency import remember, replay_or_reserve
from .routing import JobKind
from .schemas import ExportRequest, Job, JobPage, JobRequest

router = APIRouter(tags=["jobs"])


@router.post(
    "/jobs", status_code=status.HTTP_202_ACCEPTED, response_model=Job, summary="Create a job"
)
async def create_job(
    context: ContextDep,
    body: JobRequest,
    quota_policy: QuotaDep,
    idempotency_key: IdempotencyKeyDep,
    settings: Annotated[Settings, Depends(get_settings)],
    repository: Annotated[object, Depends(get_job_repository)],
    publisher: Annotated[object, Depends(get_publisher)],
    store: Annotated[object, Depends(get_idempotency_store)],
    queue_depth: Annotated[int, Depends(get_queue_depth)],
) -> Job:
    # `subject` is the user's question: it is part of the idempotency hash but never of a log line.
    payload = body.model_dump(exclude_none=True)
    replay = await replay_or_reserve(
        context,
        route="POST /jobs",
        client_key=idempotency_key,
        payload=payload,
        store=store,  # type: ignore[arg-type]
    )
    if replay is not None:
        return Job.model_validate_json(replay.response_json)

    now = datetime.now(UTC)
    record = await service.create_job(
        context,
        kind=body.kind,
        job_id=f"job-{uuid.uuid4().hex}",
        run_id=f"run-{uuid.uuid4().hex}" if body.kind is JobKind.AGENT else None,
        references={
            key: value
            for key, value in {"document_id": body.document_id, "corpus_id": body.corpus_id}.items()
            if value
        },
        policy=quota_policy,
        used=0,
        queue_depth=queue_depth,
        backpressure_threshold=settings.queue_backpressure_threshold,
        repository=repository,  # type: ignore[arg-type]
        publisher=publisher,  # type: ignore[arg-type]
        now=now,
    )
    job = Job(
        job_id=record.job_id,
        kind=record.kind,
        state=record.state,
        run_id=record.run_id,
        attempt=record.attempt,
        created_at=record.created_at,
    )
    await remember(
        context,
        route="POST /jobs",
        client_key=idempotency_key,
        payload=payload,
        response_json=job.model_dump_json(),
        status_code=status.HTTP_202_ACCEPTED,
        now=now,
        store=store,  # type: ignore[arg-type]
    )
    return job


@router.get("/jobs", response_model=JobPage, summary="List jobs")
async def list_jobs(
    context: ContextDep,
    repository: Annotated[object, Depends(get_job_repository)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> JobPage:
    require_permission(context, Action.JOB_READ)
    items, next_cursor = await repository.list(  # type: ignore[attr-defined]
        filters={"tenant_id": str(context.tenant_id)}, limit=limit, cursor=cursor
    )
    return JobPage(items=tuple(items), next_cursor=next_cursor)


@router.get("/jobs/{job_id}", response_model=Job, summary="Job state")
async def read_job(
    context: ContextDep,
    job_id: str,
    repository: Annotated[object, Depends(get_job_repository)],
) -> Job:
    require_permission(context, Action.JOB_READ)
    job = await repository.get(  # type: ignore[attr-defined]
        filters={"tenant_id": str(context.tenant_id), "job_id": job_id}
    )
    if not isinstance(job, Job):
        raise NotFound("job not found", job_id=job_id)
    return job


@router.post(
    "/exports",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Job,
    tags=["exports"],
    summary="Request an export of a reviewed result",
)
async def create_export(
    context: ContextDep,
    body: ExportRequest,
    quota_policy: QuotaDep,
    idempotency_key: IdempotencyKeyDep,
    settings: Annotated[Settings, Depends(get_settings)],
    repository: Annotated[object, Depends(get_job_repository)],
    publisher: Annotated[object, Depends(get_publisher)],
    queue_depth: Annotated[int, Depends(get_queue_depth)],
) -> Job:
    require_permission(context, Action.EXPORT_CREATE)
    record = await service.create_job(
        context,
        kind=JobKind.EXPORT,
        job_id=f"job-{uuid.uuid4().hex}",
        run_id=body.run_id,
        references={"format": body.format.value, "locale": body.locale or "en"},
        policy=quota_policy,
        used=0,
        queue_depth=queue_depth,
        backpressure_threshold=settings.queue_backpressure_threshold,
        repository=repository,  # type: ignore[arg-type]
        publisher=publisher,  # type: ignore[arg-type]
        now=datetime.now(UTC),
    )
    return Job(
        job_id=record.job_id,
        kind=record.kind,
        state=record.state,
        run_id=record.run_id,
        attempt=record.attempt,
        created_at=record.created_at,
    )

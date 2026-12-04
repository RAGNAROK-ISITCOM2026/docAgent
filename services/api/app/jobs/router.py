"""`/api/v1/jobs` and `/api/v1/exports`: the two routes that turn a request into durable work.

Both require an `Idempotency-Key`: a retried POST must return the first answer, not queue a second
job. Nothing long happens here — the handler validates, authorizes, records and publishes.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status

from ..core.context import DEFAULT_CORPUS
from ..core.deps import (
    ContextDep,
    IdempotencyKeyDep,
    QuotaDep,
    get_idempotency_store,
    get_job_repository,
    get_publisher,
    get_queue_depth,
    get_run_repository,
    get_settings,
    get_usage_counter,
)
from ..core.settings import Settings
from ..errors import NotFound
from ..policy import Action, QuotaKind, consume_usage_quota, require_permission
from . import service
from .findings import _assert_document_readable
from .idempotency import remember, replay_or_reserve
from .routing import JobKind
from .schemas import ExportRequest, Job, JobPage, JobRequest, RunState

# `POST /jobs` creates agent runs only, so this route spends one quota. Kept as a mapping rather
# than inlined because `service.create_job` meters by kind and the route is where the counter is
# consulted; if the request enum ever widens, this is the line that has to widen with it.
_QUOTA_FOR: dict[JobKind, QuotaKind] = {JobKind.AGENT: QuotaKind.JOBS_PER_HOUR}

router = APIRouter(tags=["jobs"])

# One constant per route, so the same client key on two different routes derives two keys.
_JOB_ROUTE = "POST /jobs"
_EXPORT_ROUTE = "POST /exports"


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
    counter: Annotated[object, Depends(get_usage_counter)],
    runs: Annotated[object, Depends(get_run_repository)],
) -> Job:
    # `subject` is the user's question: it is part of the idempotency hash but never of a log line.
    payload = body.model_dump(exclude_none=True)
    replay = await replay_or_reserve(
        context,
        route=_JOB_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        store=store,  # type: ignore[arg-type]
    )
    if replay is not None:
        return Job.model_validate_json(replay.response_json)

    now = datetime.now(UTC)
    # Always minted: this route creates agent runs, and an agent run has a run id by definition.
    run_id = f"run-{uuid.uuid4().hex}"
    # The quota is reserved atomically here, not merely read: `consume_usage_quota` increments,
    # compares, releases on refusal and raises `quota_exceeded` with a `Retry-After` itself. This
    # replaces `used=0`, which made `consume_quota` compare 0 against the limit so that no
    # per-period quota could ever trip. The verdict's `used` is then handed to `create_job`, whose
    # own `consume_quota` re-checks the same authoritative number rather than a zero.
    verdict = await consume_usage_quota(
        context,
        _QUOTA_FOR.get(body.kind, QuotaKind.JOBS_PER_HOUR),
        policy=quota_policy,
        counter=counter,  # type: ignore[arg-type]
        now_epoch_seconds=int(time.time()),
    )
    job_id = f"job-{uuid.uuid4().hex}"
    record = await service.create_job(
        context,
        kind=body.kind,
        job_id=job_id,
        run_id=run_id,
        references=_references_for(body, run_id=run_id),
        policy=quota_policy,
        used=verdict.used,
        queue_depth=queue_depth,
        backpressure_threshold=settings.queue_backpressure_threshold,
        repository=repository,  # type: ignore[arg-type]
        publisher=publisher,  # type: ignore[arg-type]
        now=now,
    )
    # The run row, AFTER the job. The schema decides this order, not a preference:
    # `runs_job_fk` references (tenant_id, job_id), so a run cannot exist before its job does.
    #
    # Until this existed the API minted a run id, published a job and stored no run at all, so
    # `GET /runs/{run_id}` answered 404 for a run the caller had just been handed. The run page,
    # the review queue and the decision journal were all blocked behind that one absence.
    insert_run = getattr(runs, "insert", None)
    if callable(insert_run):
        await insert_run(
            tenant_id=str(context.tenant_id),
            run_id=run_id,
            job_id=record.job_id,
            attempt=record.attempt,
            state=RunState.ACCEPTED,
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
        route=_JOB_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        response_json=job.model_dump_json(),
        status_code=status.HTTP_202_ACCEPTED,
        now=now,
        store=store,  # type: ignore[arg-type]
    )
    return job


def _references_for(body: JobRequest, *, run_id: str | None) -> dict[str, object]:
    """The references `agent.runs` requires, from what the request actually carries.

    Only an agent run reaches here — `JobRequest.kind` is narrowed to that one member — so there
    is no per-kind branch to write. The other three kinds are created by the routes that own
    their inputs and build their own references.

    `subject` is deliberately absent: the user's question is stored with the run and read back
    over `GET /internal/v1/runs/{run_id}/command`. It never rides the bus.
    """
    return {
        "plan_ref": f"plan:{run_id}",
        "corpus_id": body.corpus_id or DEFAULT_CORPUS,
        "document_ids": [body.document_id] if body.document_id else [],
    }


@router.get("/jobs", response_model=JobPage, summary="List jobs")
async def list_jobs(
    request: Request,
    context: ContextDep,
    repository: Annotated[object, Depends(get_job_repository)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    document_id: Annotated[str | None, Query(max_length=64)] = None,
) -> JobPage:
    require_permission(context, Action.JOB_READ)
    # The tenant clause is unconditional and `document_id` only narrows inside it: a filter is
    # never allowed to be the thing that scopes a read. Added because `jobs.document_id` has been
    # written on every create since 0003_jobs_runs while no parameter could read it back, so a
    # surface holding a document could not reach its runs.
    filters: dict[str, str] = {"tenant_id": str(context.tenant_id)}
    if document_id:
        # The document read gate BEFORE the job read, the one `GET /documents/{id}/runs` takes.
        # `JOB_READ` alone let any reader or auditor in the tenant probe a document they cannot
        # read -- a quarantined one included -- and learn that it exists, with its jobs, runs and
        # error codes. Unreadable, quarantined, foreign and missing all raise the same
        # `not_found`, so the filter is no longer an existence oracle.
        await _assert_document_readable(request, context, document_id)
        filters["document_id"] = document_id
    items, next_cursor = await repository.list(  # type: ignore[attr-defined]
        filters=filters, limit=limit, cursor=cursor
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
    store: Annotated[object, Depends(get_idempotency_store)],
    queue_depth: Annotated[int, Depends(get_queue_depth)],
    counter: Annotated[object, Depends(get_usage_counter)],
) -> Job:
    require_permission(context, Action.EXPORT_CREATE)
    # The key was required here but never recorded, so the header was a gate rather than
    # deduplication and a retried export queued a second render. Reported by teammate F.
    payload = body.model_dump(exclude_none=True)
    replay = await replay_or_reserve(
        context,
        route=_EXPORT_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        store=store,  # type: ignore[arg-type]
    )
    if replay is not None:
        return Job.model_validate_json(replay.response_json)

    now = datetime.now(UTC)
    verdict = await consume_usage_quota(
        context,
        QuotaKind.EXPORTS_PER_DAY,
        policy=quota_policy,
        counter=counter,  # type: ignore[arg-type]
        now_epoch_seconds=int(time.time()),
    )
    record = await service.create_job(
        context,
        kind=JobKind.EXPORT,
        job_id=f"job-{uuid.uuid4().hex}",
        run_id=body.run_id,
        references={
            # A reference to the reviewed result, not the result. The worker fetches it under ACL.
            "result_ref": f"run:{body.run_id}",
            "format": body.format.value,
            "locale": body.locale or "en",
            "include_citations": body.include_citations,
        },
        policy=quota_policy,
        used=verdict.used,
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
        route=_EXPORT_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        response_json=job.model_dump_json(),
        status_code=status.HTTP_202_ACCEPTED,
        now=now,
        store=store,  # type: ignore[arg-type]
    )
    return job

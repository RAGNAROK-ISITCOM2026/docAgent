"""`/api/v1/jobs` and `/api/v1/exports`: the two routes that turn a request into durable work.

Both require an `Idempotency-Key`: a retried POST must return the first answer, not queue a second
job. Nothing long happens here — the handler validates, authorizes, records and publishes.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from typing import Annotated

from docagent_shared import RequestContext, Sensitivity
from fastapi import APIRouter, Depends, Query, Request, status

from ..core.context import DEFAULT_CORPUS
from ..core.deps import (
    ContextDep,
    IdempotencyKeyDep,
    QuotaDep,
    get_adapter,
    get_document_repository,
    get_idempotency_store,
    get_job_repository,
    get_publisher,
    get_queue_depth,
    get_rights_repository,
    get_run_repository,
    get_settings,
    get_usage_counter,
)
from ..core.logging import StructuredLogger
from ..core.settings import Settings
from ..documents import service as documents
from ..documents.schemas import Document
from ..errors import NotFound, ReviewRequired, ValidationFailed
from ..policy import Action, QuotaKind, consume_usage_quota, require_permission
from ..realtime import service as realtime
from ..realtime.authorization import authorize_export
from ..realtime.events import UNASSIGNED_SEQUENCE, AguiEvent, EventType
from ..realtime.ws_router import _run_access
from . import service
from .findings import _assert_document_readable
from .idempotency import remember, replay_or_reserve
from .routing import JobKind
from .run_command import build_run_command
from .schemas import ExportRequest, Job, JobPage, JobRequest, RunState

# `POST /jobs` creates agent runs only, so this route spends one quota. Kept as a mapping rather
# than inlined because `service.create_job` meters by kind and the route is where the counter is
# consulted; if the request enum ever widens, this is the line that has to widen with it.
_QUOTA_FOR: dict[JobKind, QuotaKind] = {JobKind.AGENT: QuotaKind.JOBS_PER_HOUR}

router = APIRouter(tags=["jobs"])
_log = StructuredLogger()

# One constant per route, so the same client key on two different routes derives two keys.
_JOB_ROUTE = "POST /jobs"
_EXPORT_ROUTE = "POST /exports"


@router.post(
    "/jobs", status_code=status.HTTP_202_ACCEPTED, response_model=Job, summary="Create a job"
)
async def create_job(
    request: Request,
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
    document_repository: Annotated[object, Depends(get_document_repository)],
    rights_repository: Annotated[object, Depends(get_rights_repository)],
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

    # The document read gate BEFORE any durable work: a run over a document the caller cannot
    # read (quarantined, foreign, erased, restricted) is `not_found` here, not a job the worker
    # would later refuse. It also yields the sensitivity the run command records.
    document = None
    if body.document_id:
        document = await documents.read_document(
            context,
            body.document_id,
            repository=document_repository,  # type: ignore[arg-type]
            rights_repository=rights_repository,
        )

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
    # The run command, AFTER the run row (`run_commands_run_fk`). The publish above may already
    # have reached a worker; it treats a missing command as transient (404 -> requeue), so this
    # order is safe. The question lives here, inline and API-only, and never on the bus.
    await _store_run_command(
        request, context, body, run_id=run_id, job_id=record.job_id, document=document
    )
    await _announce_run(request, context, run_id=run_id, job_id=record.job_id)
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


async def _announce_run(
    request: Request, context: RequestContext, *, run_id: str, job_id: str
) -> None:
    """Journal `run_accepted`, so a client subscribing right away has a first frame.

    Nothing was journalled at creation, so the stream stayed silent until the worker finished.
    Best effort: the run row and the job already exist, and a journal fault must not turn an
    accepted run into a 500 the client would retry into a second job.
    """
    journal = getattr(request.app.state, "event_journal", None)
    if journal is None:
        return
    try:
        await realtime.emit(
            context,
            AguiEvent(
                event=EventType.RUN_ACCEPTED,
                run_id=run_id,
                job_id=job_id,
                correlation_id=str(context.correlation_id),
                sequence=UNASSIGNED_SEQUENCE,
                emitted_at=datetime.now(UTC),
                state=RunState.ACCEPTED,
            ),
            journal=journal,
            fanout=getattr(request.app.state, "fanout", None),
            hub=getattr(request.app.state, "realtime_hub", None),
        )
    except Exception as exc:  # noqa: BLE001 - see the docstring.
        _log.warn(
            "jobs.run_accepted_not_journalled",
            run_id=run_id,
            error_class=type(exc).__name__,
        )


async def _store_run_command(
    request: Request,
    context: RequestContext,
    body: JobRequest,
    *,
    run_id: str,
    job_id: str,
    document: Document | None,
) -> None:
    commands = get_adapter(request, "run_command_repository")
    legal_basis: str | None = None
    purpose: str | None = None
    if body.document_id:
        legal_basis, purpose = await commands.processing_grounds(
            tenant_id=str(context.tenant_id), document_id=body.document_id
        )
    command = build_run_command(
        context,
        subject=body.subject,
        document_ids=[body.document_id] if body.document_id else [],
        # The document's own corpus wins over a client-supplied one: the gate read it.
        corpus_id=(document.corpus_id if document else None) or body.corpus_id or DEFAULT_CORPUS,
        # No document: unknown sensitivity is Sensitive (fail closed).
        sensitivity=document.sensitivity if document else Sensitivity.SENSITIVE,
        rag_enabled=document.rag_enabled if document else False,
        legal_basis=legal_basis,
        purpose=purpose,
    )
    await commands.insert(
        tenant_id=str(context.tenant_id),
        run_id=run_id,
        job_id=job_id,
        plan_ref=f"plan:{run_id}",
        command=command,
    )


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
    request: Request,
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
    runs: Annotated[object, Depends(get_run_repository)],
) -> Job:
    require_permission(context, Action.EXPORT_CREATE)
    # The gate, in this order: permission, the run's ACL on every document it read (frozen
    # included), an APPROVING review, then the citations rule. Nothing is recorded or queued
    # before all four pass, so a refused export leaves no row and no message behind.
    access = await _run_access(request.app, context, body.run_id)
    authorize_export(context, access)
    review = await runs.review_record(  # type: ignore[attr-defined]
        filters={"tenant_id": str(context.tenant_id), "run_id": body.run_id}
    )
    if review is None or review.decision != "approve":
        raise ReviewRequired("an export needs an approving review", run_id=body.run_id)
    if body.include_citations is False:
        # An export without provenance is not a DocAgent export, and the worker refuses one.
        raise ValidationFailed(
            "an export without citations is not permitted", field="include_citations"
        )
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
    job_id = f"job-{uuid.uuid4().hex}"
    locale = body.locale or "en"
    exports = get_adapter(request, "artifact_store")
    # The row first, so a delivery can never arrive for an export with no requester recorded:
    # the job row stores neither the run nor who asked, and the worker renders AS that person.
    await exports.insert_requested(
        tenant_id=str(context.tenant_id),
        export_id=job_id,
        run_id=body.run_id,
        format=body.format.value,
        locale=locale,
        correlation_id=str(context.correlation_id),
        requested_by=str(context.user_id),
        requested_roles=sorted(role.value for role in context.roles),
        acl_version=str(context.acl_version),
        corpus_id=str(context.corpus_id),
    )
    try:
        record = await _queue_export(
            context,
            body,
            job_id=job_id,
            locale=locale,
            policy=quota_policy,
            used=verdict.used,
            queue_depth=queue_depth,
            settings=settings,
            repository=repository,
            publisher=publisher,
            now=now,
        )
    except Exception:
        # Fails CLOSED for the row: a request that never reached the queue must not poll as
        # "pending" for ever. Best effort; a failed delete leaves a queued row that expires.
        await exports.delete_requested(tenant_id=str(context.tenant_id), export_id=job_id)
        raise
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


async def _queue_export(
    context: RequestContext,
    body: ExportRequest,
    *,
    job_id: str,
    locale: str,
    policy: object,
    used: int,
    queue_depth: int,
    settings: Settings,
    repository: object,
    publisher: object,
    now: datetime,
) -> service.JobRecord:
    return await service.create_job(
        context,
        kind=JobKind.EXPORT,
        job_id=job_id,
        run_id=body.run_id,
        references={
            # A reference to the reviewed result, not the result. The worker fetches it under ACL.
            "result_ref": f"run:{body.run_id}",
            "format": body.format.value,
            "locale": locale,
            "include_citations": True,
            "theme": body.theme.value,
        },
        policy=policy,  # type: ignore[arg-type]
        used=used,
        queue_depth=queue_depth,
        backpressure_threshold=settings.queue_backpressure_threshold,
        repository=repository,  # type: ignore[arg-type]
        publisher=publisher,  # type: ignore[arg-type]
        now=now,
    )

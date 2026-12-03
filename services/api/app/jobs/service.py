"""The handoff from a request to durable asynchronous work.

Order is fixed and not negotiable: authorize -> quota -> back-pressure -> PostgreSQL row ->
RabbitMQ publish with confirms. The row exists before the message, so a publish failure leaves a
visible job rather than a lost one, and the message carries references only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from docagent_shared import RequestContext

from ..core.broker import Publisher, guard_payload, message_headers
from ..core.logging import StructuredLogger
from ..policy import Action, QuotaKind, QuotaPolicy, admit, consume_quota, require_permission
from .routing import JobKind, JobState, route_for

_log = StructuredLogger()


@dataclass(frozen=True, slots=True)
class JobRecord:
    job_id: str
    tenant_id: str
    kind: JobKind
    state: JobState
    run_id: str | None
    attempt: int
    created_at: datetime


class JobRepository(Protocol):
    async def insert(self, record: JobRecord) -> None: ...

    async def mark_publish_failed(self, *, tenant_id: str, job_id: str) -> None: ...


_QUOTA_BY_KIND = {
    JobKind.OCR: QuotaKind.DOCUMENTS_PER_DAY,
    JobKind.AGENT: QuotaKind.JOBS_PER_HOUR,
    JobKind.EXPORT: QuotaKind.EXPORTS_PER_DAY,
}


async def create_job(
    context: RequestContext,
    *,
    kind: JobKind,
    job_id: str,
    run_id: str | None,
    references: dict[str, Any],
    policy: QuotaPolicy,
    used: int,
    queue_depth: int,
    backpressure_threshold: int,
    repository: JobRepository,
    publisher: Publisher,
    now: datetime,
) -> JobRecord:
    require_permission(context, Action.JOB_CREATE)
    quota_kind = _QUOTA_BY_KIND.get(kind)
    if quota_kind is not None:
        consume_quota(policy, quota_kind, used=used)
    admit(queue_depth, threshold=backpressure_threshold)

    record = JobRecord(
        job_id=job_id,
        tenant_id=str(context.tenant_id),
        kind=kind,
        state=JobState.QUEUED,
        run_id=run_id,
        attempt=1,
        created_at=now,
    )
    await repository.insert(record)

    route = route_for(kind)
    payload = guard_payload(
        {
            "tenant_id": str(context.tenant_id),
            "job_id": job_id,
            "run_id": run_id or str(context.run_id),
            "correlation_id": str(context.correlation_id),
            "kind": kind.value,
            "attempt": 1,
            **references,
        }
    )
    try:
        await publisher.publish(
            route.exchange, route.routing_key, payload, message_headers(context)
        )
    except Exception:
        # The job row stays, flagged: an operator can replay it. Nothing is silently dropped.
        await repository.mark_publish_failed(tenant_id=str(context.tenant_id), job_id=job_id)
        _log.error("job.publish.failed", job_id=job_id, kind=kind.value)
        raise

    _log.info("job.queued", job_id=job_id, kind=kind.value, queue_depth=queue_depth)
    return record


__all__ = ["JobRecord", "JobRepository", "create_job"]

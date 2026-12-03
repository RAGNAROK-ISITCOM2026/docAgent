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
from ..errors import ValidationFailed
from ..policy import Action, QuotaKind, QuotaPolicy, admit, consume_quota, require_permission
from .messages import build_message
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
    # The document this job is about, so `runs -> jobs -> documents` can be joined later.
    # Without it `jobs.document_id` is never written, and the run-access join that the whole
    # realtime surface authorises through returns no rows — see `composition.PostgresRunAccess`.
    document_id: str | None = None
    # How many documents the request named. The join can carry exactly one, so anything else
    # means the recorded set is incomplete and the access provider must refuse rather than
    # authorise against a subset: a partial document set makes a run look MORE readable, because
    # `realtime.authorization._decide` denies only on the documents it is given.
    document_count: int = 0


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
    publish: bool = True,
    hold_reason_code: str | None = None,
) -> JobRecord:
    """Authorize, meter, record, publish — in that order.

    `publish=False` records the row in `JobState.HELD` and stops. It exists for one case: a
    document the quarantine gate has not released. The job is the durable intent and PostgreSQL is
    the source of truth, so the row is written; the broker is only the transport and must not
    carry work for a document nobody is allowed to open yet. `hold_reason_code` is logged with it,
    so a held job is visible as held rather than looking like a lost publish.
    """
    require_permission(context, Action.JOB_CREATE)
    quota_kind = _QUOTA_BY_KIND.get(kind)
    if quota_kind is not None:
        consume_quota(policy, quota_kind, used=used)
    admit(queue_depth, threshold=backpressure_threshold)

    named = _documents_named(references)
    if len(named) > 1:
        # The interim guard against the over-grant, placed at creation rather than at read.
        #
        # `jobs` has ONE `document_id` column, so a job naming several documents cannot be
        # recorded completely. `composition.PostgresRunAccess` then authorises a subscribe
        # against the documents it can see, and `realtime.authorization._decide` denies only on
        # the documents it is GIVEN — so a partial set authorises against a subset. A caller who
        # may read document 1 but not document 2 of a two-document run would be allowed.
        #
        # The decision therefore has to be refused while the set is still in hand. Refusing at
        # read time would need the count persisted, and no column holds it; refusing here makes
        # "every persisted run names at most one document" an invariant instead of a check,
        # which is the same move as `run_claims.holder` being unable to hold a user id.
        #
        # Nothing in the API does this today (`POST /jobs` passes at most one id and the socket's
        # `start` passes none), so this costs no behaviour and closes the widening. A
        # `run_documents` table removes the need for it and makes these runs work.
        _log.security(
            "job.document_set_not_recordable",
            kind=kind.value,
            result_count=len(named),
            reason_code="document_set_not_recordable",
            tenant_id=str(context.tenant_id),
            correlation_id=str(context.correlation_id),
        )
        raise ValidationFailed(
            "a job may name at most one document until the run-document table exists",
            field="document_ids",
            reason_code="document_set_not_recordable",
            observed=len(named),
            limit=1,
        )
    record = JobRecord(
        job_id=job_id,
        tenant_id=str(context.tenant_id),
        kind=kind,
        # `held` when the publish is withheld, so the row says what is true. Recording a withheld
        # job as `queued` would make it indistinguishable from one the broker has seen, and an
        # operator looking for stuck work would have no way to tell them apart.
        state=JobState.QUEUED if publish else JobState.HELD,
        run_id=run_id,
        attempt=1,
        created_at=now,
        document_id=named[0] if named else None,
        document_count=len(named),
    )
    await repository.insert(record)

    if not publish:
        _log.warn(
            "job.held",
            job_id=job_id,
            kind=kind.value,
            state=record.state.value,
            reason_code=hold_reason_code or "publish_withheld",
        )
        return record

    route = route_for(kind)
    # The message is shaped by its queue contract and validated against the generated model for
    # the routing key, so the bus guard cannot drift from the schema. It used to be one flat dict
    # for every kind, which no contract accepted — every publish would have been refused.
    payload = guard_payload(
        build_message(
            context,
            kind=kind,
            job_id=job_id,
            run_id=run_id,
            attempt=record.attempt,
            policy=policy,
            references=references,
        ),
        routing_key=route.routing_key,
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


def _documents_named(references: dict[str, Any]) -> tuple[str, ...]:
    """Every document this job is about, from whichever reference key names it.

    `document_id` for OCR and export, `document_ids` for an agent run. Returned as a tuple so
    the count survives into the row even though only the first id has a column to live in.
    """
    single = references.get("document_id")
    if single:
        return (str(single),)
    many = references.get("document_ids") or ()
    return tuple(str(item) for item in many if item)


__all__ = ["JobRecord", "JobRepository", "create_job"]

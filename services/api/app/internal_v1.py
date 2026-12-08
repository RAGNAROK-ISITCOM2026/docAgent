"""`/internal/v1` — the service-to-service surface the workers already name in their ports.

Four routes here, all of which existed only as docstrings before this module, plus the two
content-bearing run routes in `internal_runs.py` (listed last):

| route | port |
| --- | --- |
| `GET /internal/v1/runs/{run_id}/command` | `worker-agent` `orchestrator.ports.RunInputPort` |
| `POST /internal/v1/runs/{run_id}/claim` | `worker-agent` `orchestrator.ports.RunLedgerPort.claim` |
| `PATCH /internal/v1/runs/{run_id}` | `RunLedgerPort.finish` **and** `RunCallbackPort.report` |
| `PATCH /internal/v1/documents/{document_id}/versions/{version_id}/ocr` | `worker-ocr` `worker_ocr.ports.OcrCallbackPort` |
| `GET /internal/v1/runs/{run_id}/evidence-blocks` (`internal_runs.py`) | `worker-agent` `InternalEvidenceBlocks` |
| `PUT /internal/v1/runs/{run_id}/outputs` (`internal_runs.py`) | `worker-agent` `orchestrator.ports.RunOutputPort` |

`PATCH /runs/{run_id}` serves two ports with two different bodies, which is `worker-agent`'s
shape and not a choice made here: the ledger settles the run (`{terminal, status, failure_code}`)
and the callback reports the outcome projection. They are told apart by `terminal`.

**This surface must never be edge-reachable, and that is enforced, not hoped for.**
`core.middleware` routes every path under `/internal/v1` through `identity.internal_principal`,
which requires *both* a peer inside `API_INTERNAL_PEER_CIDRS` *and* a `Remote-Service` named in
that surface's allowlist, and refuses any request carrying `Remote-User`.
`Settings.__post_init__` refuses to start when the internal network overlaps
`API_TRUSTED_PROXY_CIDRS`, so a request that arrived through `edge-auth` cannot satisfy the peer
check even if a reverse-proxy rule is missing. Both allowlists are empty by default: the surface
is off until an operator turns it on. The routes are also `include_in_schema=False` — the public
OpenAPI document describes the browser plane, and this is not it.

**No `RequestContext` is built from a header here.** A worker has no tenant membership and no
role, so `resolve_identity` would refuse it — and should. The tenant is a property of the job the
worker names, not of the caller: every route takes it (from `X-Tenant-Id`, see `_tenant_of`),
re-reads the row under a tenant-scoped query, and treats "no row for that tenant" as 404. A
worker naming another tenant's run therefore learns nothing and changes nothing.

**The routes in this module carry no document content.** The models forbid every field the
workers do not send, and the fields they do send are statuses, codes, counts and object
references. The one exception in this module is the run command's `request`, which holds the
user's question (`repr=False`, never logged). Document text and generated outputs cross only the
two routes in `internal_runs.py`, which read as the run's caller and re-check every citation.

**Two of these routes are also AG-UI producers**, and that constrains their bodies. `PATCH /runs`
and `PATCH /documents/.../ocr` each append exactly one event to the journal, so the callback
fields that are re-published on the stream — `correlation_id`, `run_id`, `job_id`, `error_code`,
`failure_code`, `review_reason_key` — are validated against
`realtime.events`' own types at this boundary rather than against this module's looser aliases.
The ordering is why: both handlers write their domain row *before* they journal, so a value this
route accepted and `AguiEvent` then refused would leave the run or the document updated, no event
emitted, and a 500 on the wire. A refusal belongs at the edge, as a 422 naming the field.

**Why the tenant may arrive in a header here, when `Remote-Tenant` is refused on the public
plane.** It looks like the same thing and is not. On the public plane a forwarded tenant would be
a claim about *who the caller is*, and the platform — not the caller — decides that, which is why
`resolve_identity` resolves it from recorded membership and `DROPPED_HEADERS` contains
`remote-tenant`. Here `X-Tenant-Id` says only *which row to read*, from a caller already
authenticated as a named service on the worker network, and every route puts it in the WHERE
clause and answers 404 when the row is not that tenant's. So naming another tenant yields nothing
and changes nothing: the header selects a scope, it does not grant one. A disagreement between
the header and a body-carried tenant is refused rather than resolved — two sources that differ
means one is wrong, and guessing which would be the bug.

**The contract for this surface lives here**, not in `openapi/api-v1.yaml`: that document
describes what is served behind `edge-auth`, these routes are excluded from it
(`include_in_schema=False`), and publishing them there would create a second source of truth that
can drift from the worker ports. The authority is the Python Protocol in each worker
(`orchestrator/ports.py`, `worker_ocr/ports.py`) whose docstring names the route; this module is
the other half, and the two agreeing is the proof. The shapes:

```
GET   /internal/v1/runs/{run_id}/command?plan_ref=<=512
      X-Tenant-Id: <tenant>   Remote-Service: <agent worker>
      200 -> {request, policy, plan, roles[], acl_version, llm, llm_refusal_code}
             llm: {provider_id, mode, model_id, base_url, key_ref_name, max_output_tokens,
                   timeout_seconds, max_retries, max_run_tokens, max_run_cost_micros} | null
             resolved at READ time from the tenant's current activation; null always comes
             with llm_refusal_code. Names a key REFERENCE, never a key.
      404 unknown / other tenant

POST  /internal/v1/runs/{run_id}/claim
      X-Tenant-Id, Remote-Service          body {attempt: 1..100}
      200 -> {claimed, run_id, attempt, reason}
             reason in {already_settled, lease_taken_over, null}
      423 -> a live lease is held by another worker (transient; requeue)
      404 -> unknown run / other tenant
      `claimed: false` means ALREADY SETTLED and nothing else - the consumer acknowledges and
      drops the delivery on a false, so a false for a busy run would lose the run silently.

PATCH /internal/v1/runs/{run_id}          (two ports, told apart by `terminal`)
      RunLedgerPort.finish:   {terminal: true, status, failure_code?}
      RunCallbackPort.report: {tenant_id, correlation_id, run_id, job_id, caller_kind,
                               status, error_code?, review_reason_key?, steps_used?,
                               tool_calls_used?, section_count?}
      200 -> {accepted: true, sequence}    409 path/body run_id disagree   404 other tenant
      also appends one AG-UI event: state, review_required, reason_key, error_code, metrics

POST  /internal/v1/runs/{run_id}/progress  (RunProgressPort.node)
      body {tenant_id, correlation_id, run_id, job_id, caller_kind,
            event: step_started|step_finished|step_failed, step_id, error_code?}
      200 -> {accepted: true, sequence}    409 path/body disagree   404 unknown run / other tenant
      journals one AG-UI event; the run row is not touched

PATCH /internal/v1/documents/{document_id}/versions/{version_id}/ocr
      body: the shared envelope + payload = PipelineResult.callback_payload()
      200 -> {accepted: true, sequence}
      409 -> the result does not apply to the document's current state
      404 -> unknown document / other tenant
      also appends one AG-UI event: step_id=ocr, review_required, error_code, metrics

GET   /internal/v1/runs/{run_id}/evidence-blocks          (internal_runs.py)
      X-Tenant-Id, Remote-Service
      200 -> {acl_version, corpus_id, rag_enabled, frozen, truncated,
              acl_principals[], acl_roles[],   (the document's grants, sorted)
              blocks[<=5000]: {document_id, version_id, source_hash, page_number, block_id,
                               text<=20000, sensitivity}}
      read AS THE RUN'S CALLER through documents.service.read_document_text
      404 unknown run / other tenant / no document / unreadable for the caller

PUT   /internal/v1/runs/{run_id}/outputs                  (internal_runs.py)
      X-Tenant-Id, Remote-Service
      body {outputs_version: 1, workflow, report?: Report, analysis?: Analysis,
            findings[<=500]: Finding}           (the API's own stored shapes)
      200 -> {accepted: true, stored}           stored=false: already stored, not rewritten
      422 -> names another run, or cites a document the run did not name

Field shapes on the stream-bound fields, enforced here (see `realtime/events.py`):
      correlation_id  ^[A-Za-z0-9._-]{8,128}$        run_id, job_id  ^[A-Za-z0-9_-]{1,64}$
      error_code, failure_code  ^[a-z_]{,64}$        review_reason_key  ^[a-z0-9._]{,128}$
```
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

from docagent_shared import CorrelationId, RequestContext, RunId, TenantId
from fastapi import APIRouter, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .core.context import DEFAULT_CORPUS
from .core.deps import get_adapter
from .core.identity import InternalPrincipal, internal_principal
from .core.logging import StructuredLogger
from .core.middleware import INTERNAL_PREFIX
from .documents.quarantine import may_transition
from .documents.schemas import DocumentState
from .errors import Conflict, NotFound, RunClaimHeld
from .jobs.run_command import PROVIDER_ID, envelope_of, resolve_llm_target
from .jobs.schemas import RunState
from .realtime import service as realtime

# The envelope, plus its own field types for the callback fields that are re-published on the
# AG-UI stream. Validating those HERE is the difference between a structured 422 naming the field
# and a `ValidationError` raised deep inside a handler — after the document or run row has already
# been written, which would leave the state changed, no event journalled and a 500 on the wire.
from .realtime.events import (
    UNASSIGNED_SEQUENCE,
    AguiEvent,
    EventType,
    Metrics,
)
from .realtime.events import CorrelationId as StreamCorrelationId
from .realtime.events import ErrorCode as StreamErrorCode
from .realtime.events import Identifier as StreamIdentifier
from .realtime.events import ReasonKey as StreamReasonKey
from .realtime.events import StepId as StreamStepId

router = APIRouter(prefix=INTERNAL_PREFIX, tags=["internal"], include_in_schema=False)
_log = StructuredLogger()

Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
]
CodeKey = Annotated[str, StringConstraints(max_length=64, pattern=r"^[a-z0-9._]+$")]
ObjectRef = Annotated[str, StringConstraints(min_length=1, max_length=512)]
ContentHash = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]


class _Model(BaseModel):
    # Mirrors every other model in this unit: an unexpected field is contract drift or an
    # injection attempt. On this surface that matters more, not less — a worker payload that grew
    # a text field would otherwise be stored and streamed without anyone noticing.
    model_config = ConfigDict(frozen=True, extra="forbid")


class _WorkerIdentity(_Model):
    """`job.log_fields()` on both workers: the envelope every callback shares.

    `correlation_id`, `run_id` and `job_id` carry the AG-UI envelope's own types rather than this
    module's looser `Identifier`, because all three are re-published on the event stream: a value
    this route accepted but `AguiEvent` refuses would fail *after* the row was written.
    `tenant_id` keeps the local type — it is a WHERE clause here and never reaches a frame.
    """

    tenant_id: Identifier
    correlation_id: StreamCorrelationId
    # OPTIONAL on the base, because an OCR job created by a deposit belongs to no run:
    # `documents/router.py` passes `run_id=None` to `jobs.create_job`, the broker message carries
    # null, and the worker echoes back what it was given. Required here, this field refused EVERY
    # callback from a successful extraction with `422 run_id: Field required` -- the document
    # stayed `accepted` for good and `ocr.callback_failed` was the only trace of it.
    #
    # `RunCallback` re-declares it as required below: a run callback without its run is
    # meaningless, and only the OCR surface has a legitimate no-run case.
    run_id: StreamIdentifier | None = None
    job_id: StreamIdentifier
    caller_kind: Literal["user", "service"]


class RunCommandEnvelope(_Model):
    """The answer to `GET /runs/{run_id}/command`, mirroring `orchestrator.ports.RunInput`.

    `request`, `policy` and `plan` are deliberately opaque here. They are **validated by
    `worker-agent`'s own `RunInput`** — the orchestrator owns those shapes, and restating them in
    the API plane would create a second definition to drift against. What the API owns, and does
    validate, is the envelope: the authorization facts it issued when the run was created.

    `roles` and `acl_version` are the caller's effective rights *at the moment the run command was
    created*. The worker re-checks them and never widens them.
    """

    request: dict[str, Any] = Field(repr=False)  # holds the user's question; never logged
    policy: dict[str, Any]
    plan: dict[str, Any]
    roles: tuple[CodeKey, ...]
    acl_version: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    # Resolved at READ time from the tenant's current activation, so a deactivation applies to a
    # queued run at once. Names a key reference, never a key. None comes with a refusal code.
    llm: dict[str, Any] | None = None
    llm_refusal_code: CodeKey | None = None


class RunCallback(_WorkerIdentity):
    """`PATCH /runs/{run_id}` — `orchestrator.consumer._report`'s payload, field for field."""

    # Required again on this surface: a run callback with no run has nothing to settle, and
    # `_assert_run_matches` compares it against the path. The base is optional only for OCR.
    run_id: StreamIdentifier
    status: Literal["succeeded", "failed", "cancelled", "awaiting_review", "timed_out"]
    # Both are re-published on the stream, so both carry the envelope's types. See
    # `_WorkerIdentity`.
    error_code: StreamErrorCode | None = None
    review_reason_key: StreamReasonKey | None = None
    steps_used: int | None = Field(default=None, ge=0)
    tool_calls_used: int | None = Field(default=None, ge=0)
    section_count: int | None = Field(default=None, ge=0)


class RunProgress(_WorkerIdentity):
    """`POST /runs/{run_id}/progress` — one graph node starting, finishing or failing.

    Narrates only: the run row is not touched, so a lost progress call changes nothing the API
    vouches for. A step key and a code, never content.
    """

    run_id: StreamIdentifier
    event: Literal["step_started", "step_finished", "step_failed"]
    step_id: StreamStepId
    error_code: StreamErrorCode | None = None


class OcrResult(_Model):
    """`PipelineResult.callback_payload()` — a reference to the IR, never the IR."""

    status: Literal["succeeded", "failed", "needs_review", "rejected"]
    # Re-published on the stream; the envelope's type, for the reason in `_WorkerIdentity`.
    error_code: StreamErrorCode | None = None
    ir_object_ref: ObjectRef | None = None
    ir_version: Identifier | None = None
    source_hash: ContentHash | None = None
    # The digest of the IR bytes AS STORED, reported by the worker that wrote them.
    # `document_versions_ready_needs_ir` requires `ir_storage_key` AND `ir_sha256` for 'ready',
    # so without this a version could never become readable -- and because `_Model` forbids
    # extras, the worker's `PipelineResult.callback_payload()` already sent it and was refused
    # with `422 payload.ir_sha256: Extra inputs are not permitted`. Two halves of one defect:
    # the hash the schema demands was being sent and thrown away.
    #
    # It is `sha256:<hex>` on the wire and `bytea` in the column; the adapter decodes. Only the
    # writer can produce it honestly, which is why it travels with the result rather than being
    # recomputed from a re-read of the object.
    ir_sha256: ContentHash | None = None
    validation: dict[str, Any] | None = None
    pages_needing_review_list: tuple[int, ...] = ()
    # `PipelineMetrics.log_fields()`: counts and durations. `stage_durations` is stage name -> ms.
    page_count: int = Field(ge=0)
    pages_native: int = Field(default=0, ge=0)
    pages_ocr: int = Field(default=0, ge=0)
    pages_failed: int = Field(default=0, ge=0)
    pages_needing_review: int = Field(default=0, ge=0)
    size_bytes: int = Field(default=0, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    stage_durations: dict[str, int] = Field(default_factory=dict)


class OcrCallback(_WorkerIdentity):
    """`PATCH /documents/{id}/versions/{version_id}/ocr`, as `worker.py:294` sends it."""

    payload: OcrResult


class RunLedgerFinish(_Model):
    """`PATCH /runs/{run_id}` as `RunLedgerPort.finish` sends it.

    The same path serves two ports, with two bodies: the ledger settles the run, and the callback
    reports the outcome projection. They are told apart by `terminal`, which only this one has.
    The tenant arrives in `X-Tenant-Id` for both.
    """

    terminal: Literal[True]
    status: Literal["pending", "running", "awaiting_review", "completed", "failed"]
    # Becomes the event's `error_code`, so it carries the envelope's type. See `_WorkerIdentity`.
    failure_code: StreamErrorCode | None = None


class ClaimRequest(_Model):
    """`POST /runs/{run_id}/claim` — the idempotency boundary for one delivery."""

    attempt: int = Field(ge=1, le=100)


class ClaimVerdict(_Model):
    """`claimed` is the whole contract; the rest is for an operator reading a log.

    **`claimed: false` means "already settled, safe to acknowledge"** and nothing else. The
    consumer acknowledges the delivery and drops it on a false, so returning false for a run that
    is merely busy would silently lose it. A live lease is `423 Locked` instead, which the worker
    treats as transient and requeues.
    """

    claimed: bool
    run_id: Identifier
    attempt: int = Field(ge=1)
    reason: CodeKey | None = None


class CallbackAccepted(_Model):
    """What a worker needs back: that it landed, and where in the journal it landed."""

    accepted: Literal[True] = True
    sequence: int = Field(ge=0)


@router.get(
    "/runs/{run_id}/command",
    response_model=RunCommandEnvelope,
    summary="The stored run command (worker-agent RunInputPort)",
)
async def read_run_command(
    request: Request,
    run_id: Annotated[str, Path(max_length=64)],
    tenant_id: Annotated[str | None, Query(max_length=64)] = None,
    plan_ref: Annotated[str | None, Query(max_length=512)] = None,
) -> RunCommandEnvelope:
    """The subject question and the plan never travel on the bus, so the worker reads them here.

    The tenant arrives as a query parameter and lands in the WHERE clause, not in a filter after
    it. An unknown `(tenant_id, run_id)` is 404 — the same answer a wrong tenant gets, so this
    route cannot be used to discover that another tenant's run exists.
    """
    principal = _principal(request, request.app.state.settings.internal_agent_service_ids)
    # `X-Tenant-Id` is what the worker's client actually sends; the query parameter is kept as a
    # fallback so a hand-made call still works.
    scoped = _scoped(_tenant_of(request, tenant_id), run_id=run_id)
    repository = get_adapter(request, "run_command_repository")
    stored = await repository.get(filters=scoped, plan_ref=plan_ref)
    if stored is None:
        raise NotFound("run command not found", run_id=run_id)
    llm, refusal = await _llm_target_for(request, principal, scoped, run_id, stored)
    _log.info(
        "internal.run_command.read",
        run_id=run_id,
        service_id=principal.service_id,
        tenant_id=scoped["tenant_id"],
        llm_bound=llm is not None,
        reason_code=refusal,
    )
    return RunCommandEnvelope.model_validate(
        envelope_of(stored) | {"llm": llm, "llm_refusal_code": refusal}
    )


async def _llm_target_for(
    request: Request,
    principal: InternalPrincipal,
    scoped: dict[str, Any],
    run_id: str,
    stored: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """The run's LLM target from the CURRENT activation, or a refusal code. Never a fallback.

    A command stored before 0020 (no `document_ids`) or one naming no document gets no target: an
    LLM answer must be about a document the run's caller could read.
    """
    document_ids = stored.get("document_ids") or []
    if not document_ids:
        return None, "no_document"
    row = await get_adapter(request, "document_repository").get(
        filters={"tenant_id": scoped["tenant_id"], "document_id": str(document_ids[0])}
    )
    if row is None:
        return None, "document_unavailable"
    activation = await get_adapter(request, "provider_repository").get(
        tenant_id=scoped["tenant_id"], provider_id=PROVIDER_ID
    )
    return resolve_llm_target(
        _service_context(principal, scoped["tenant_id"], run_id, f"cid-run-{run_id}"[:64]),
        settings=request.app.state.settings,
        registry=get_adapter(request, "model_registry"),
        activation=activation,
        sensitivity=stored.get("policy", {}).get("sensitivity"),
        frozen=bool(row.acl.frozen or row.acl.access_blocked),
        resolver=get_adapter(request, "dns_resolver"),
    )


@router.patch(
    "/runs/{run_id}",
    response_model=CallbackAccepted,
    status_code=status.HTTP_200_OK,
    summary="Agent run outcome (worker-agent RunCallbackPort)",
)
async def report_run(
    request: Request,
    run_id: Annotated[str, Path(max_length=64)],
    body: RunCallback | RunLedgerFinish,
) -> CallbackAccepted:
    """Record the run's outcome, then append one journal event so the stream finally moves.

    The run row is updated first and the event second, for the same reason the job row precedes
    the broker publish: the journal narrates state that is already true.
    """
    principal = _principal(request, request.app.state.settings.internal_agent_service_ids)
    if isinstance(body, RunCallback) and body.run_id != run_id:
        # The path and the body must agree, or one of them is being used to redirect the write.
        raise Conflict("run id in the path and the body disagree", run_id=run_id)
    declared = body.tenant_id if isinstance(body, RunCallback) else None
    scoped = _scoped(_tenant_of(request, declared), run_id=run_id)

    runs = get_adapter(request, "run_repository")
    updated = await runs.record_state(
        filters=scoped,
        state=_run_state(body.status),
        # Persisted, not only narrated: `GET /runs/{id}` reads the row, so a count carried only
        # on the stream event read back as 0 on every reload.
        tool_calls_used=body.tool_calls_used if isinstance(body, RunCallback) else None,
    )
    if updated is None:
        raise NotFound("run not found", run_id=run_id)
    if isinstance(body, RunLedgerFinish):
        # Settling the ledger is what makes a later redelivery a duplicate; `claim` reads it.
        await get_adapter(request, "run_ledger").finish(
            filters=scoped, status=body.status, failure_code=body.failure_code
        )

    error_code = body.error_code if isinstance(body, RunCallback) else body.failure_code
    correlation_id = (
        body.correlation_id if isinstance(body, RunCallback) else f"cid-run-{run_id}"[:64]
    )
    event_type = _run_event(body.status)
    sequence = await realtime.emit(
        _service_context(principal, scoped["tenant_id"], run_id, correlation_id),
        AguiEvent(
            event=event_type,
            run_id=run_id,
            job_id=body.job_id if isinstance(body, RunCallback) else None,
            correlation_id=correlation_id,
            # The journal assigns the cursor; `emit` re-stamps the event before fan-out.
            sequence=UNASSIGNED_SEQUENCE,
            emitted_at=datetime.now(UTC),
            # The state the row now holds, not a guess: `record_state` has already applied it.
            state=updated.state,
            review_required=updated.state is RunState.AWAITING_REVIEW,
            reason_key=body.review_reason_key if isinstance(body, RunCallback) else None,
            error_code=_failure_code(event_type, error_code),
            metrics=_run_metrics(body),
        ),
        journal=get_adapter(request, "event_journal"),
        fanout=getattr(request.app.state, "fanout", None),
        hub=getattr(request.app.state, "realtime_hub", None),
    )
    _log.info(
        "internal.run.reported",
        run_id=run_id,
        job_id=body.job_id if isinstance(body, RunCallback) else None,
        service_id=principal.service_id,
        state=body.status,
        error_code=error_code,
        sequence=sequence,
    )
    return CallbackAccepted(sequence=sequence)


@router.post(
    "/runs/{run_id}/progress",
    response_model=CallbackAccepted,
    status_code=status.HTTP_200_OK,
    summary="Agent run node progress (worker-agent RunProgressPort)",
)
async def report_progress(
    request: Request,
    run_id: Annotated[str, Path(max_length=64)],
    body: RunProgress,
) -> CallbackAccepted:
    """Journal one per-node event, so the stream moves while the run is working.

    Until this existed the worker reported only its outcome, and the run page and the pipeline
    view stayed on "no events" for the whole length of a run. The run must exist in the caller's
    tenant, the same 404 as every other route here.
    """
    principal = _principal(request, request.app.state.settings.internal_agent_service_ids)
    if body.run_id != run_id:
        raise Conflict("run id in the path and the body disagree", run_id=run_id)
    scoped = _scoped(_tenant_of(request, body.tenant_id), run_id=run_id)
    held = await get_adapter(request, "run_repository").get(filters=scoped)
    if held is None:
        raise NotFound("run not found", run_id=run_id)
    event_type = EventType(body.event)
    sequence = await realtime.emit(
        _service_context(principal, scoped["tenant_id"], run_id, body.correlation_id),
        AguiEvent(
            event=event_type,
            run_id=run_id,
            job_id=body.job_id,
            correlation_id=body.correlation_id,
            sequence=UNASSIGNED_SEQUENCE,
            emitted_at=datetime.now(UTC),
            step_id=body.step_id,
            progress=1.0 if event_type is EventType.STEP_FINISHED else None,
            error_code=_failure_code(event_type, body.error_code),
        ),
        journal=get_adapter(request, "event_journal"),
        fanout=getattr(request.app.state, "fanout", None),
        hub=getattr(request.app.state, "realtime_hub", None),
    )
    return CallbackAccepted(sequence=sequence)


@router.post(
    "/runs/{run_id}/claim",
    response_model=ClaimVerdict,
    status_code=status.HTTP_200_OK,
    summary="Claim a run for one delivery (worker-agent RunLedgerPort)",
)
async def claim_run(
    request: Request,
    run_id: Annotated[str, Path(max_length=64)],
    body: ClaimRequest,
) -> ClaimVerdict:
    """The only thing between a redelivery and a second execution of the same run.

    Three outcomes, and the difference between them is the whole point:

    * **`claimed: true`** — this delivery owns the run. A lease is recorded against the calling
      service, and nothing else may claim it until the lease expires.
    * **`claimed: false`** — the run is already settled. The worker acknowledges the redelivery
      and produces no second report. This is the *only* false, because the consumer drops the
      delivery on it: a false for a run that is merely busy would lose the run silently.
    * **`423 Locked`** — a live lease is held. The worker treats it as transient and requeues, so
      the delivery survives until the lease expires.

    A worker that died mid-run leaves its claim open, and **the lease expiry here is what releases
    it** — the worker never decides that a foreign claim is stale, and its port offers no method
    to. That decision belongs to the ledger because the ledger is the only party that can see all
    the claimants.
    """
    principal = _principal(request, request.app.state.settings.internal_agent_service_ids)
    tenant_id = _tenant_of(request)
    scoped = _scoped(tenant_id, run_id=run_id)

    ledger = get_adapter(request, "run_ledger")
    verdict = await ledger.claim(filters=scoped, attempt=body.attempt, holder=principal.service_id)
    if verdict is None:
        raise NotFound("run not found", run_id=run_id)
    if verdict.held_by_another:
        # 423, not 409: a lock that will clear on its own is not a conflict to resolve, and the
        # worker's classification already treats both as transient.
        raise RunClaimHeld(
            "the run is claimed by another worker",
            run_id=run_id,
            reason_code="lease_held",
        )
    _log.info(
        "internal.run.claim",
        run_id=run_id,
        service_id=principal.service_id,
        attempt=body.attempt,
        decision="allow" if verdict.claimed else "deny",
        reason_code=verdict.reason,
    )
    return ClaimVerdict(
        claimed=verdict.claimed, run_id=run_id, attempt=body.attempt, reason=verdict.reason
    )


@router.patch(
    "/documents/{document_id}/versions/{version_id}/ocr",
    response_model=CallbackAccepted,
    status_code=status.HTTP_200_OK,
    summary="OCR result for one version (worker-ocr OcrCallbackPort)",
)
async def report_ocr(
    request: Request,
    document_id: Annotated[str, Path(max_length=64)],
    version_id: Annotated[str, Path(max_length=64)],
    body: OcrCallback,
) -> CallbackAccepted:
    """Record the OCR outcome against one immutable version.

    The target state comes from the result, and the transition is *checked* against the document
    state machine in `documents.quarantine` rather than assigned: a version that is not in a state
    OCR may finish from is a `conflict`, not an overwrite. The chain
    `accepted -> extracting -> ready` is accepted in one call because the worker only reports the
    end of it.
    """
    principal = _principal(request, request.app.state.settings.internal_ocr_service_ids)
    scoped = _scoped(
        _tenant_of(request, body.tenant_id), document_id=document_id, version_id=version_id
    )

    documents = get_adapter(request, "document_repository")
    row = await documents.get(
        filters={"tenant_id": scoped["tenant_id"], "document_id": document_id}
    )
    if row is None:
        raise NotFound("document not found", document_id=document_id)

    target = _document_state(body.payload)
    if not _reachable(row.metadata.state, target):
        raise Conflict(
            "ocr result does not apply to this document state",
            document_id=document_id,
            state=row.metadata.state.value,
        )
    await documents.record_ocr(
        filters=scoped,
        state=target,
        page_count=body.payload.page_count,
        ir_object_ref=body.payload.ir_object_ref,
        ir_sha256=body.payload.ir_sha256,
        error_code=body.payload.error_code,
    )

    event_type = (
        EventType.STEP_FAILED if body.payload.status == "failed" else EventType.STEP_FINISHED
    )
    if body.run_id is None:
        # A deposit's OCR job belongs to no run, so there is no stream to publish to and no
        # journal cursor to report. `AguiEvent.run_id` is non-null in the contract, so the
        # alternative is to invent one -- putting a frame on a stream no client can subscribe
        # to, and writing a journal row under a run that does not exist. The outcome is already
        # recorded above, and the workspace reads document state, not this stream.
        _log.info(
            "internal.ocr.reported",
            document_id=document_id,
            version_id=version_id,
            job_id=body.job_id,
            service_id=principal.service_id,
            state=target.value,
            page_count=body.payload.page_count,
            duration_ms=body.payload.duration_ms,
            error_code=body.payload.error_code,
            reason_code="no_run_no_stream",
        )
        return CallbackAccepted(sequence=0)

    sequence = await realtime.emit(
        _service_context(principal, scoped["tenant_id"], body.run_id, body.correlation_id),
        AguiEvent(
            event=event_type,
            run_id=body.run_id,
            job_id=body.job_id,
            correlation_id=body.correlation_id,
            # The journal assigns the cursor; `emit` re-stamps the event before fan-out.
            sequence=UNASSIGNED_SEQUENCE,
            emitted_at=datetime.now(UTC),
            step_id="ocr",
            # A version parked in `needs_review` is waiting on a human, and the client has no
            # other way to learn that from a `step_finished` frame.
            review_required=target is DocumentState.NEEDS_REVIEW,
            error_code=_failure_code(event_type, body.payload.error_code),
            # A duration is explicitly in the contract's metric set. `page_count` is not, and is
            # not added: it describes the document rather than the step.
            metrics=Metrics(duration_ms=body.payload.duration_ms),
        ),
        journal=get_adapter(request, "event_journal"),
        fanout=getattr(request.app.state, "fanout", None),
        hub=getattr(request.app.state, "realtime_hub", None),
    )
    _log.info(
        "internal.ocr.reported",
        document_id=document_id,
        version_id=version_id,
        job_id=body.job_id,
        service_id=principal.service_id,
        state=target.value,
        page_count=body.payload.page_count,
        duration_ms=body.payload.duration_ms,
        error_code=body.payload.error_code,
        sequence=sequence,
    )
    return CallbackAccepted(sequence=sequence)


def _principal(request: Request, allowed: tuple[str, ...]) -> InternalPrincipal:
    """The surface-specific half of the trust check.

    The middleware has already proved the peer is on the worker network and the service is one of
    the configured workers. This narrows it to *this* surface's allowlist, so the OCR worker
    cannot post agent run outcomes and the agent worker cannot post OCR results. It re-derives the
    principal from the request rather than trusting `scope["internal_principal"]`, so the check
    stays honest if the middleware is ever reordered or removed.
    """
    peer = request.client.host if request.client else None
    return internal_principal(
        dict(request.headers),
        peer=peer,
        internal=getattr(request.app.state, "internal_proxies", None),
        allowed_service_ids=allowed,
    )


TENANT_HEADER: Final = "x-tenant-id"


def _tenant_of(request: Request, declared: str | None = None) -> str | None:
    """The tenant for this call: `X-Tenant-Id`, cross-checked against any body-carried value.

    Reading a tenant from a header would be indefensible on the public plane — that is exactly
    what `Remote-Tenant` is refused for. It is a different thing here, and the difference is what
    makes it safe: on the public plane the header would be a claim about *who the caller is*,
    while here it only says *which row to read*. The caller is already an authenticated service on
    the worker network, and the route scopes its query by this value and answers 404 when the row
    is not that tenant's — so naming another tenant yields nothing and changes nothing.

    A disagreement between the header and the body is refused rather than resolved. Two sources
    that differ means one of them is wrong, and guessing which would be the bug.
    """
    header = (request.headers.get(TENANT_HEADER) or "").strip() or None
    if header and declared and header != declared:
        raise Conflict("tenant in the header and the body disagree", reason_code="tenant_mismatch")
    return header or declared


def _scoped(tenant_id: str | None, **keys: str) -> dict[str, Any]:
    """Build the WHERE clause. A callback with no tenant is 404, never a query run unscoped."""
    if not tenant_id:
        raise NotFound("not found")
    return {"tenant_id": tenant_id, **keys}


def _service_context(
    principal: InternalPrincipal, tenant_id: str, run_id: str, correlation_id: str
) -> RequestContext:
    """A context for the journal write, with **no roles**.

    The worker is not acting for a user and holds nothing from the role matrix. This context
    exists so the journal row is tenant-scoped and correlated, and `realtime.emit` reads nothing
    else from it. The empty role set means it cannot be mistaken for an authorization.
    """
    return RequestContext(
        tenant_id=TenantId(tenant_id),
        user_id=principal.service_id,
        roles=frozenset(),
        acl_version="0",
        corpus_id=DEFAULT_CORPUS,
        run_id=RunId(run_id),
        correlation_id=CorrelationId(correlation_id),
    )


# Two vocabularies on one path. `RunCallbackPort` reports an outcome
# (succeeded/failed/cancelled/awaiting_review/timed_out); `RunLedgerPort.finish` settles the
# ledger (pending/running/awaiting_review/completed/failed). The ledger's three own statuses were
# absent from both maps and fell through to the fail-closed branch, so a ledger settling a run as
# `completed` recorded it as FAILED and narrated `step_failed` on the stream. Mapped now — and an
# unknown status still fails closed, because these are no longer unknown.
_RUN_STATE = {
    "succeeded": RunState.COMPLETED,
    "failed": RunState.FAILED,
    "cancelled": RunState.CANCELLED,
    "awaiting_review": RunState.AWAITING_REVIEW,
    "timed_out": RunState.FAILED,
    "completed": RunState.COMPLETED,
    "running": RunState.RUNNING,
    # `RunState` has no `pending`: a run the ledger has not started is one the API has accepted.
    "pending": RunState.ACCEPTED,
}

_RUN_EVENT = {
    "succeeded": EventType.RUN_COMPLETED,
    "failed": EventType.STEP_FAILED,
    "cancelled": EventType.RUN_CANCELLED,
    "awaiting_review": EventType.APPROVAL_REQUIRED,
    "timed_out": EventType.STEP_FAILED,
    "completed": EventType.RUN_COMPLETED,
    "running": EventType.STEP_STARTED,
    "pending": EventType.RUN_ACCEPTED,
}

# The workers' own code for a failure they could not classify, reused rather than invented.
_UNCLASSIFIED_FAILURE: Final = "unhandled_worker_error"


def _run_state(status_value: str) -> RunState:
    # A status nobody mapped is a failure, not a success: unknown fails closed.
    return _RUN_STATE.get(status_value, RunState.FAILED)


def _run_event(status_value: str) -> EventType:
    return _RUN_EVENT.get(status_value, EventType.STEP_FAILED)


def _failure_code(event: EventType, error_code: str | None) -> str | None:
    """A failure event must name a code, so a worker that omitted one gets the generic one.

    `agui_event_journal_failure_has_code` CHECKs this in the database and is right to: a stream
    that stops without saying why cannot be explained to a reviewer. Substituting here rather
    than letting the INSERT refuse the row matters because both callbacks write their domain row
    *before* they journal — a refused row would leave the run or the document updated with no
    event and a 500 on the wire.
    """
    if event is not EventType.STEP_FAILED:
        return error_code
    return error_code or _UNCLASSIFIED_FAILURE


def _run_metrics(body: RunCallback | RunLedgerFinish) -> Metrics | None:
    """Counters the contract declares, and only those.

    `section_count` is deliberately not carried: the contract's metric set is closed, and a
    section count describes the shape of the document rather than the shape of the run.
    """
    if not isinstance(body, RunCallback):
        return None
    if body.steps_used is None and body.tool_calls_used is None:
        return None
    return Metrics(steps_done=body.steps_used, tool_calls_used=body.tool_calls_used)


def _document_state(result: OcrResult) -> DocumentState:
    """Only a succeeded run with nothing flagged reaches `ready`."""
    if result.status == "rejected":
        return DocumentState.REJECTED
    if result.status == "failed":
        # The bytes are still fine; the extraction is not. A human looks at it.
        return DocumentState.NEEDS_REVIEW
    if result.status == "needs_review" or result.pages_needing_review > 0:
        return DocumentState.NEEDS_REVIEW
    return DocumentState.READY


def _reachable(current: DocumentState, target: DocumentState) -> bool:
    """Direct, or through `extracting` — the hop the worker performs but never reports."""
    if may_transition(current, target):
        return True
    return may_transition(current, DocumentState.EXTRACTING) and may_transition(
        DocumentState.EXTRACTING, target
    )


__all__ = [
    "CallbackAccepted",
    "ClaimRequest",
    "ClaimVerdict",
    "OcrCallback",
    "OcrResult",
    "RunCallback",
    "RunCommandEnvelope",
    "RunLedgerFinish",
    "RunProgress",
    "router",
]

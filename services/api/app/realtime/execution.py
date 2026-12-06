"""What a client command actually *does*, behind `commands.Executor`.

Before this module existed `ws_router` called `dispatch(...)` without `execute=`, so the branch in
`commands.dispatch` that runs the command never fired. Every `start`, `approve`, `reject` and
`cancel` was validated, authorized, **memoised as executed** and acknowledged with `command_ack`
while nothing happened — and because the acknowledgement was remembered, a correct retry replayed
the fake answer instead of repairing it. A reviewer's approval was recorded as done and was not.

`dispatch` guarantees the order around this module: authorization has already run (on this frame,
replay or not) and the idempotency key has already been reserved, so `execute` is reached exactly
once per command. It must therefore be the only place the side effect lives.

Two rules shape it:

* **The journal is written before the fan-out.** `service.emit` appends to the durable journal and
  only then publishes to Redis, so a reconnecting client replays from PostgreSQL. A fan-out failure
  stays best effort, because the truth is already stored.
* **A command never widens anything.** `start` creates a job through the same `jobs.service` path
  as `POST /jobs` — same quota, same back-pressure, same row-before-publish ordering. There is no
  shortcut here that the REST surface does not also take.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from docagent_shared import RequestContext

from ..core.broker import Publisher
from ..core.logging import StructuredLogger
from ..errors import InternalError
from ..jobs import service as jobs
from ..jobs.routing import JobKind
from ..jobs.schemas import Run, RunState
from ..policy import QuotaKind, QuotaPolicy, consume_usage_quota
from ..policy.quotas import DEFAULT_POLICY
from . import service
from .authorization import Command, RunAccess
from .commands import ClientCommand
from .events import UNASSIGNED_SEQUENCE, AguiEvent, EventType

_log = StructuredLogger()


class RunRepository(Protocol):
    """The run's own state. PostgreSQL is the source of truth; the stream only narrates it."""

    async def get(self, *, filters: dict[str, Any]) -> Run | None: ...

    async def record_review(
        self,
        *,
        filters: dict[str, Any],
        decision: str,
        reason_key: str | None,
        note: str | None,
        reviewed_by: str,
    ) -> Run | None: ...

    async def record_state(
        self,
        *,
        filters: dict[str, Any],
        state: RunState,
        tool_calls_used: int | None = None,
    ) -> Run | None: ...


# One command -> one event. `reject` is not a cancellation and `approve` is not a completion: the
# run continues either way, so both are reported as the review step finishing, with the outcome in
# the step key rather than in free text that could echo a document.
#
# The keys are underscored because `serverEvent.step_id` is `^[a-z0-9_-]+$`: the dotted form these
# carried before (`review.approved`) is not a valid step id, so the browser's frame validation
# would have refused the very events that tell a reviewer their decision landed.
_EVENT_FOR: dict[Command, tuple[EventType, str]] = {
    Command.START: (EventType.RUN_ACCEPTED, "run_accepted"),
    Command.APPROVE: (EventType.STEP_FINISHED, "review_approved"),
    Command.REJECT: (EventType.STEP_FINISHED, "review_rejected"),
    Command.CANCEL: (EventType.RUN_CANCELLED, "run_cancelled"),
}


def build_executor(app: Any) -> Any:
    """Bind the adapters on `app.state` into a `commands.Executor`.

    A factory rather than a class, so the socket handler stays a function of its adapters and a
    deployment missing one fails on the command that needs it — with `missing_adapter` and the
    adapter's name — instead of at import time or, worse, silently.
    """

    async def execute(context: RequestContext, access: RunAccess, frame: ClientCommand) -> None:
        state = app.state
        journal = _require(state, "event_journal")
        runs: RunRepository = _require(state, "run_repository")
        fanout = getattr(state, "fanout", None)
        hub = getattr(state, "realtime_hub", None)
        filters = {"tenant_id": str(context.tenant_id), "run_id": access.run_id}
        now = datetime.now(UTC)

        # The event narrates state that is already true, so the run's state comes back from the
        # write rather than being assumed from the command. A repository that returned no row
        # leaves it unset: absent is honest, where a guessed state would be a stream that
        # contradicts the database.
        run_state: RunState | None = None
        review_required: bool | None = None

        if frame.command is Command.START:
            await _start_run(context, access, state=state, now=now)
            # `start` is an acceptance and not an execution: the worker moves the run on from here.
            run_state = RunState.ACCEPTED
        elif frame.command is Command.CANCEL:
            # Recorded, not published: cancelling is a state change the worker observes through
            # its ledger. A "stop" message on the bus would race the work it is trying to stop.
            cancelled = await runs.record_state(filters=filters, state=RunState.CANCELLED)
            run_state = cancelled.state if cancelled is not None else None
        else:
            decision = "approve" if frame.command is Command.APPROVE else "reject"
            reviewed = await runs.record_review(
                filters=filters,
                decision=decision,
                reason_key=frame.reason_key,
                # The socket frame has no note field, so there is nothing to store. The parameter
                # stays in the port because `POST /runs/{run_id}/review` does carry one.
                note=None,
                # The socket's authenticated identity, the same one `authorize_command` checked.
                reviewed_by=context.user_id,
            )
            run_state = reviewed.state if reviewed is not None else None
            # The gate is satisfied either way: a rejection is a decision, not a missing one.
            review_required = False

        event_type, step_id = _EVENT_FOR[frame.command]
        await service.emit(
            context,
            AguiEvent(
                event=event_type,
                run_id=access.run_id,
                correlation_id=frame.correlation_id,
                # The journal assigns the cursor; `emit` re-stamps the event before fan-out.
                sequence=UNASSIGNED_SEQUENCE,
                emitted_at=now,
                step_id=step_id,
                state=run_state,
                review_required=review_required,
                # A catalogue key, so the stream can say WHY a reviewer refused without a sentence
                # a document could have supplied. `None` for the other three commands.
                reason_key=frame.reason_key,
            ),
            journal=journal,
            fanout=fanout,
            hub=hub,
        )
        _log.info(
            "realtime.command.executed",
            run_id=access.run_id,
            kind=frame.command.value,
            correlation_id=frame.correlation_id,
        )

    return execute


async def _start_run(
    context: RequestContext, access: RunAccess, *, state: Any, now: datetime
) -> None:
    """`start` is a job creation, and takes the identical path `POST /jobs` takes."""
    policy: QuotaPolicy = getattr(state, "quota_policy", DEFAULT_POLICY)
    settings = _require(state, "settings")
    repository: jobs.JobRepository = _require(state, "job_repository")
    publisher: Publisher = _require(state, "publisher")
    verdict = await consume_usage_quota(
        context,
        QuotaKind.JOBS_PER_HOUR,
        policy=policy,
        counter=_require(state, "usage_counter"),
        now_epoch_seconds=int(time.time()),
    )
    await jobs.create_job(
        context,
        kind=JobKind.AGENT,
        job_id=f"job-{uuid.uuid4().hex}",
        run_id=access.run_id,
        references={
            # The plan and the subject question stay in PostgreSQL; the bus carries the pointer.
            "plan_ref": f"plan:{access.run_id}",
            "corpus_id": context.corpus_id,
        },
        policy=policy,
        used=verdict.used,
        queue_depth=await queue_depth_of(state),
        backpressure_threshold=settings.queue_backpressure_threshold,
        repository=repository,
        publisher=publisher,
        now=now,
    )


# Larger than any configured threshold: an unreadable queue counts as over the limit.
_DEPTH_UNKNOWN = 10**9


async def queue_depth_of(state: Any) -> int:
    """Same contract as `core.deps.get_queue_depth`, for the socket, which has no `Request`."""
    probe = getattr(state, "queue_depth_probe", None)
    if probe is None:
        depth = getattr(state, "queue_depth", None)
        return int(depth) if isinstance(depth, int) else _DEPTH_UNKNOWN
    try:
        return int(await probe())
    except Exception:  # noqa: BLE001
        return _DEPTH_UNKNOWN


def _require(state: Any, name: str) -> Any:
    adapter = getattr(state, name, None)
    if adapter is None:
        raise InternalError("adapter is not wired", reason_code="missing_adapter", field=name)
    return adapter


__all__ = ["RunRepository", "build_executor", "queue_depth_of"]

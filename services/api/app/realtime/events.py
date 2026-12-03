"""The AG-UI event envelope. Identifiers, progress and codes only.

The shape is `packages/contracts/schemas/agui-event.json#/$defs/serverEvent`, field for field.
That schema is the source of truth and this module follows it rather than the other way round,
for three reasons: it is what the generated TypeScript derives from, so the web plane's types and
`apps/web/lib/agui.ts` frame validation already expect this shape; `step_id` matches the `*_id`
convention used throughout this repository; and `emitted_at`, `review_required` and
`review_record_id` are what a reviewer's audit trail needs, so the fields the schema had and this
module lacked were not decoration.

`extra="forbid"` is the mechanism, not a style choice: it makes attaching a step's output text to
an event impossible rather than discouraged. The client fetches content through `documents`, under
ACL; the stream only says what is happening. Every field below is an identifier, a bounded number,
a boolean or a catalogue key, so there is no field a producer could smuggle a prompt, a model
response or a document fragment into — which is what lets the whole stream be journalled and
replayed without the journal becoming a content store.

This envelope sits on five surfaces at once — the journal row (`service.emit`, `journal_row`), the
SSE frame (`as_sse`), the WebSocket frames, the command executor (`execution.py`) and both
`/internal/v1` worker callbacks — so a field added here is a field added to all five.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

# The event's `state` IS the run's state, so it is the same enum rather than a copy of it: two
# declarations of one vocabulary are two things that can drift. `RunState`'s members already
# equal `serverEvent.state`'s enum exactly.
from ..jobs.schemas import RunState

# ADR 0019 and `components.schemas.ResourceId`: an opaque prefixed id (`run-<32 hex>`), so no dot
# and no colon. The looser pattern this alias carried before admitted ids that both the contract
# and the `idshape.RESOURCE_ID_PATTERN` database CHECK refuse.
Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
]
# Deliberately wider than a resource id, and the same regex as
# `db/migrations/idshape.py:CORRELATION_ID_PATTERN`: a correlation id crosses process boundaries,
# may carry a dot and runs to 128 characters. A constraint stricter than the one the request
# already passed would turn a legitimate call into a write failure.
CorrelationId = Annotated[
    str, StringConstraints(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._-]{8,128}$")
]
# A step key, not a step name: lower case, no dot. The journal's `step_code` CHECK is wider
# (`^[a-z0-9_.]{1,64}$`), so every value admitted here is storable.
StepId = Annotated[str, StringConstraints(max_length=64, pattern=r"^[a-z0-9_-]+$")]
# Mirrors `common/error.json`: the code only, never a provider message, a stack or a detail value.
ErrorCode = Annotated[str, StringConstraints(max_length=64, pattern=r"^[a-z_]+$")]
# A catalogue key. A key cannot carry an excerpt; a formatted message could.
ReasonKey = Annotated[str, StringConstraints(max_length=128, pattern=r"^[a-z0-9._]+$")]
ReviewRecordId = Annotated[str, StringConstraints(max_length=64)]

# What an event carries between construction and `service.emit`'s append. The journal assigns the
# real cursor, so there is no honest value to put here before the row exists; `emit` re-stamps the
# event with the journal's sequence before publishing it. `sequence` stays REQUIRED — the contract
# requires it — precisely so this placeholder has to be named at every call site instead of
# arriving as a silent default that could reach a client as a resume cursor of zero.
UNASSIGNED_SEQUENCE: Final = 0


class EventType(StrEnum):
    RUN_ACCEPTED = "run_accepted"
    PLAN_VALIDATED = "plan_validated"
    STEP_STARTED = "step_started"
    STEP_PROGRESS = "step_progress"
    STEP_FINISHED = "step_finished"
    STEP_FAILED = "step_failed"
    APPROVAL_REQUIRED = "approval_required"
    RUN_COMPLETED = "run_completed"
    RUN_CANCELLED = "run_cancelled"


class AgentName(StrEnum):
    """Which agent of the graph acted. A role name, never a model or a provider."""

    STRUCTURER = "structurer"
    ANALYZER = "analyzer"
    AUDITOR = "auditor"
    EDITOR = "editor"
    VERIFIER = "verifier"
    EVALUATOR = "evaluator"


class Metrics(BaseModel):
    """`serverEvent.metrics`: counters and durations, none of which reconstructs content.

    Named exactly as the contract names it, which is load-bearing rather than cosmetic: the drift
    gate pairs hand-written and generated models by class name, so a local name here would make
    this an unclassified model instead of one compared against its schema.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    duration_ms: int | None = Field(default=None, ge=0)
    tool_calls_used: int | None = Field(default=None, ge=0)
    steps_done: int | None = Field(default=None, ge=0)
    steps_total: int | None = Field(default=None, ge=0)


class AguiEvent(BaseModel):
    """One server event. Field order and required set mirror `$defs/serverEvent` exactly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event: EventType
    run_id: Identifier
    job_id: Identifier | None = None
    # Required, not optional. An event with no correlation id cannot be joined to the request that
    # caused it, and the journal row round-trips back through this model on resume — so an absent
    # correlation id used to produce a row the SSE generator would refuse mid-stream.
    correlation_id: CorrelationId
    # Monotonic per run, assigned by the journal. This is the RESUME CURSOR: a reconnecting client
    # asks for the gap after `last_sequence`, and without it a client cannot detect a gap at all.
    sequence: int = Field(ge=0)
    # The producer's clock, not the store's. The fan-out copy carries this value, so leaving the
    # journal column's `server_default now()` to fill it instead would give the live stream and the
    # replayed stream two different timestamps for one event.
    emitted_at: AwareDatetime
    step_id: StepId | None = None
    agent: AgentName | None = None
    # A fraction of the step, never of the document: a page count would hint at the content.
    progress: float | None = Field(default=None, ge=0.0, le=1.0)
    state: RunState | None = None
    review_required: bool | None = None
    review_record_id: ReviewRecordId | None = None
    reason_key: ReasonKey | None = None
    error_code: ErrorCode | None = None
    retryable: bool | None = None
    metrics: Metrics | None = None

    def as_sse(self) -> str:
        """One `text/event-stream` frame. The SSE `id:` is the resume cursor.

        Only call this on an event whose `sequence` came from the journal: a client reconnecting
        sends this value straight back as `last_sequence`, so an `UNASSIGNED_SEQUENCE` here would
        silently rewind the stream to the start of the run.
        """
        payload = self.model_dump_json(exclude_none=True)
        return f"event: {self.event.value}\nid: {self.sequence}\ndata: {payload}\n\n"


def journal_row(event: AguiEvent, *, tenant_id: str) -> dict[str, Any]:
    """PostgreSQL `agui_event_journal` is the durable journal; Redis is only the transport.

    The keys are `AguiEvent` field names rather than column names because the row makes a round
    trip: the store hands it back through `EventJournal.since` and `ws_router` re-validates it as
    an `AguiEvent` before any of it reaches a client. An adapter maps the names onto its columns
    (`step_id -> step_code`, `emitted_at -> occurred_at`, `progress -> progress_ratio`).

    **`sequence` is deliberately absent**, which makes this dict the INSERT payload and not a
    picture of the stored row. The column is `GENERATED ALWAYS AS IDENTITY`, so supplying it is
    not merely redundant — PostgreSQL 0011 refuses the statement outright:

        cannot insert a non-DEFAULT value into column "sequence"

    Verified against the live database, not read off the migration. The store assigns the cursor
    and returns it, and the row that comes back from `since` therefore carries one; an adapter
    that forwarded this dict unchanged with a `sequence` key would fail on every event.

    Eight of the envelope's fields are **live-only**: `agui_event_journal` (migration 0007) has no
    column for `job_id`, `agent`, `state`, `review_required`, `review_record_id`, `reason_key`,
    `retryable` or `metrics`, and emitting a key no adapter can store would be a row that fails at
    the INSERT. A replayed stream is therefore narrower than the live one, which is the right
    direction for a 7-day transport journal whose job is to fill a reconnection gap — the
    authoritative trail is `audit_log`. Widening it is a migration plus a retention-register
    entry, not a key added here.
    """
    return {
        "tenant_id": tenant_id,
        "run_id": event.run_id,
        "event": event.event.value,
        "step_id": event.step_id,
        "progress": event.progress,
        "error_code": event.error_code,
        "correlation_id": event.correlation_id,
        "emitted_at": event.emitted_at,
    }


def fanout_channel(tenant_id: str, run_id: str) -> str:
    return f"rt:{tenant_id}:{run_id}"


__all__ = [
    "UNASSIGNED_SEQUENCE",
    "AgentName",
    "AguiEvent",
    "EventType",
    "Metrics",
    "fanout_channel",
    "journal_row",
]

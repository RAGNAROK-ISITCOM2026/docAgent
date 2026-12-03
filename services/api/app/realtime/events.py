"""The AG-UI event envelope. Identifiers, progress and codes only.

`extra="forbid"` is the mechanism, not a style choice: it makes attaching a step's output text to
an event impossible rather than discouraged. The client fetches content through `documents`, under
ACL; the stream only says what is happening.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
]
CodeKey = Annotated[str, StringConstraints(max_length=64, pattern=r"^[a-z0-9._]+$")]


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


class AguiEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event: EventType
    run_id: Identifier
    correlation_id: Identifier | None = None
    # Monotonic per run; a reconnecting client asks for the gap after `last_sequence`.
    sequence: int = Field(default=0, ge=0)
    step: CodeKey | None = None
    progress: float | None = Field(default=None, ge=0.0, le=1.0)
    error_code: CodeKey | None = None

    def as_sse(self) -> str:
        payload = self.model_dump_json(exclude_none=True)
        return f"event: {self.event.value}\nid: {self.sequence}\ndata: {payload}\n\n"


def journal_row(event: AguiEvent, *, tenant_id: str) -> dict[str, Any]:
    """PostgreSQL `run_events` is the durable journal; Redis is only the transport."""
    return {
        "tenant_id": tenant_id,
        "run_id": event.run_id,
        "sequence": event.sequence,
        "event": event.event.value,
        "step": event.step,
        "progress": event.progress,
        "error_code": event.error_code,
        "correlation_id": event.correlation_id,
    }


def fanout_channel(tenant_id: str, run_id: str) -> str:
    return f"rt:{tenant_id}:{run_id}"


__all__ = ["AguiEvent", "EventType", "fanout_channel", "journal_row"]

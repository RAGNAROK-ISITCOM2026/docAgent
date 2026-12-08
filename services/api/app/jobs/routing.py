"""Job type -> queue, with the per-type concurrency caps the VPS budget imposes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class JobKind(StrEnum):
    OCR = "ocr"
    AGENT = "agent"
    EXPORT = "export"
    PRIVACY = "privacy"


class JobState(StrEnum):
    QUEUED = "queued"
    # The row exists and the broker has deliberately not seen it: the quarantine gate withheld
    # the publish (`create_job(publish=False)`). A persisted held row is auditable in a way an
    # absent row is not, which is the whole reason the state exists. Not terminal — releasing the
    # document moves it to `queued`. Order matches `openapi/api-v1.yaml`.
    HELD = "held"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DEAD_LETTERED = "dead_lettered"


TERMINAL_STATES: frozenset[JobState] = frozenset(
    {JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED, JobState.DEAD_LETTERED}
)


@dataclass(frozen=True, slots=True)
class Route:
    exchange: str
    routing_key: str
    max_concurrency: int
    max_attempts: int


ROUTES: dict[JobKind, Route] = {
    # OCR concurrency is 1 at start: one Tesseract process is already most of a vCPU.
    JobKind.OCR: Route("docagent.ocr.v1", "ocr.extract", 1, 3),
    JobKind.AGENT: Route("docagent.agent.v1", "agent.run", 2, 2),
    JobKind.EXPORT: Route("docagent.agent.v1", "export.render", 1, 2),
    JobKind.PRIVACY: Route("docagent.privacy.erasure.v1", "privacy.erase", 1, 5),
}


# Not a `JobKind`: an assistant reply is a chat turn, not a job row. It has no `jobs` record, no
# job state machine and no quota of the job kind, so it is kept out of `ROUTES` (which every job
# path iterates) and declared beside it. Concurrency 1 and 3 attempts: the reply is consumed inside
# the existing worker-agent process, interleaved with `agent.run` (ADR 0023).
ASSISTANT_ROUTE: Route = Route("docagent.agent.v1", "assistant.reply", 1, 3)


def route_for(kind: JobKind) -> Route:
    return ROUTES[kind]


def declared_routes() -> tuple[Route, ...]:
    """Every queue the API declares at startup: the job routes plus the assistant route."""
    return (*ROUTES.values(), ASSISTANT_ROUTE)


def may_transition(current: JobState, target: JobState) -> bool:
    if current in TERMINAL_STATES:
        return False
    if current is JobState.HELD:
        # A held job is released by being published, which makes it queued — never by going
        # straight to running. It can also be given up on without ever being published.
        return target in {JobState.QUEUED, JobState.CANCELLED, JobState.FAILED}
    if current is JobState.QUEUED:
        return target in {JobState.RUNNING, JobState.CANCELLED, JobState.FAILED}
    return target in TERMINAL_STATES


__all__ = [
    "ASSISTANT_ROUTE",
    "ROUTES",
    "TERMINAL_STATES",
    "JobKind",
    "JobState",
    "Route",
    "declared_routes",
    "may_transition",
]

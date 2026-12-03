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


def route_for(kind: JobKind) -> Route:
    return ROUTES[kind]


def may_transition(current: JobState, target: JobState) -> bool:
    if current in TERMINAL_STATES:
        return False
    if current is JobState.QUEUED:
        return target in {JobState.RUNNING, JobState.CANCELLED, JobState.FAILED}
    return target in TERMINAL_STATES


__all__ = [
    "ROUTES",
    "TERMINAL_STATES",
    "JobKind",
    "JobState",
    "Route",
    "may_transition",
]

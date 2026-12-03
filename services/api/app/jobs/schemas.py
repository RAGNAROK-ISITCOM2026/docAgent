"""Job, run, review, report and export models, mirroring `openapi/api-v1.yaml`.

`JobRequest.subject` is the user's own question: personal data, stored, never logged, and never
composed from retrieved document text.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ..documents.schemas import Provenance
from .routing import JobKind, JobState

Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
]
I18nKey = Annotated[str, StringConstraints(max_length=128, pattern=r"^[a-z0-9.]+$")]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class JobRequest(_Model):
    kind: JobKind
    document_id: Identifier | None = None
    corpus_id: Identifier | None = None
    subject: Annotated[str, StringConstraints(max_length=2000)] | None = None
    idempotency_key: Annotated[str, StringConstraints(max_length=128)] | None = None


class ErrorEnvelope(_Model):
    code: str
    message: Annotated[str, StringConstraints(max_length=512)]
    retryable: bool
    correlation_id: Annotated[str, StringConstraints(min_length=8, max_length=64)]
    retry_after_seconds: int | None = Field(default=None, ge=0)
    details: dict[str, Any] | None = None


class Job(_Model):
    job_id: Identifier
    kind: JobKind
    state: JobState
    run_id: Identifier | None = None
    attempt: int = Field(default=1, ge=1)
    created_at: datetime
    error: ErrorEnvelope | None = None


class JobPage(_Model):
    items: tuple[Job, ...]
    next_cursor: str | None = None


class RunState(StrEnum):
    ACCEPTED = "accepted"
    PLANNING = "planning"
    RUNNING = "running"
    AWAITING_REVIEW = "awaiting_review"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Run(_Model):
    run_id: Identifier
    state: RunState
    structure_id: Identifier | None = None
    template_id: Identifier | None = None
    tool_calls_used: int = Field(default=0, ge=0)
    review_required: bool = False


class ReviewVerdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    REQUEST_CHANGES = "request_changes"


class ReviewDecision(_Model):
    decision: ReviewVerdict
    # An i18n key, never free text that could echo document content back into the audit journal.
    reason_key: I18nKey
    note: Annotated[str, StringConstraints(max_length=1000)] | None = None


class SectionStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"


class ReportSection(_Model):
    section_id: Identifier
    kind: Identifier
    title_key: I18nKey
    status: SectionStatus
    body: str | None = None
    # An unsupported section carries a key, not generated prose: the gap is a finding.
    body_key: I18nKey | None = None
    citations: tuple[Provenance, ...] = ()


class Report(_Model):
    run_id: Identifier
    structure_id: Identifier
    template_id: Identifier | None = None
    adapted: tuple[str, ...] = ()
    sections: tuple[ReportSection, ...] = ()
    generated_at: datetime


class ExportFormat(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    JSON = "json"
    CSV = "csv"


class ExportRequest(_Model):
    run_id: Identifier
    format: ExportFormat
    include_citations: bool = True
    locale: Annotated[str, StringConstraints(pattern=r"^[a-z]{2}(-[A-Z]{2})?$")] | None = None


__all__ = [
    "ErrorEnvelope",
    "ExportFormat",
    "ExportRequest",
    "I18nKey",
    "Job",
    "JobPage",
    "JobRequest",
    "Report",
    "ReportSection",
    "ReviewDecision",
    "ReviewVerdict",
    "Run",
    "RunState",
    "SectionStatus",
]

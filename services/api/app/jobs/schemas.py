"""Job, run, review, report and export models, mirroring `openapi/api-v1.yaml`.

`JobRequest.subject` is the user's own question: personal data, stored, never logged, and never
composed from retrieved document text.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from docagent_shared.errors import FieldInvariantError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ..documents.schemas import Provenance
from .routing import JobKind, JobState

Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
]
I18nKey = Annotated[str, StringConstraints(max_length=128, pattern=r"^[a-z0-9.]+$")]
# `I18nKey` forbids `_`, which every finding, claim and resolution key in
# `packages/contracts/schemas/{finding,claim}.json` uses (`^[a-z0-9._]+$`). Reusing `I18nKey` for
# them would reject `audit.finding.missing_mandatory_field` — a contract-legal value — so the two
# vocabularies are separate types rather than one approximate one.
CatalogueKey = Annotated[str, StringConstraints(max_length=128, pattern=r"^[a-z0-9._]+$")]
# A claim's `field_key`: names WHAT is claimed (`contract.end_date`). Never a free-text question.
FieldKey = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[a-z0-9_.]+$")]
LanguageTag = Annotated[str, StringConstraints(pattern=r"^[a-z]{2}(-[A-Z]{2})?$")]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class JobRequest(_Model):
    """`POST /jobs` creates an **agent run and nothing else**.

    `kind` is narrowed to one member rather than left as `JobKind`, so the refusal happens in
    validation as a 422 a client can act on. Left wide, a `kind: "ocr"` body was accepted by the
    model, reached `create_job`, and raised `missing_reference` as a 500 — because an OCR message
    needs `version_id` and `object_ref`, which only the upload path knows. The other three kinds
    are created by the route that owns their inputs: `POST /documents`, `POST /exports` and
    `POST /privacy/rights-requests`.

    `Job.kind` below stays wide on purpose: jobs of all four kinds exist and are reported. Only
    the *request* narrows. Mirrors `JobRequest` in `openapi/api-v1.yaml`, whose enum is `[agent]`.
    """

    # `Literal[JobKind.AGENT]`, not `Literal["agent"]`: the value stays a `JobKind`, so
    # `create_job(kind=body.kind)` and the quota lookup keep working on the enum they expect.
    kind: Literal[JobKind.AGENT]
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
    # `CatalogueKey`, not `I18nKey`: the templates name sections `report.section.executive_summary`
    # and the agent contract allows `_` (`_agent-envelope.json`). With `I18nKey` every report that
    # held such a section was refused 422 at `PUT /internal/v1/runs/{id}/outputs` (2026-12-08).
    title_key: CatalogueKey
    status: SectionStatus
    body: str | None = None
    # An unsupported section carries a key, not generated prose: the gap is a finding.
    body_key: CatalogueKey | None = None
    citations: tuple[Provenance, ...] = ()
    # Whether the template requires this section. Optional so a producer that does not know
    # says nothing rather than something false; export reads it, and the default is not-required.
    required: bool = False


class Report(_Model):
    run_id: Identifier
    structure_id: Identifier
    template_id: Identifier | None = None
    adapted: tuple[str, ...] = ()
    sections: tuple[ReportSection, ...] = ()
    generated_at: datetime


# --- findings: `GET /runs/{run_id}/findings` ----------------------------------------------------
# Mirrors `packages/contracts/schemas/finding.json` and the `Finding` the Auditor emits
# (`services/worker-agent/agents/base/contract.py`). Three enums are restated rather than imported
# from `worker-agent`: that unit is a different deployment unit and is not importable from here,
# and a wire shape this plane validates against must be declared in this plane.


class FindingType(StrEnum):
    CONTRADICTION = "contradiction"
    UNSUPPORTED_STATEMENT = "unsupported_statement"
    MISSING_MANDATORY_FIELD = "missing_mandatory_field"
    INCONSISTENT_AMOUNT = "inconsistent_amount"
    INCONSISTENT_DATE = "inconsistent_date"
    EXPIRED_VALIDITY = "expired_validity"
    DUPLICATE_CLAUSE = "duplicate_clause"
    UNSIGNED_DOCUMENT = "unsigned_document"
    ILLEGIBLE_PAGE = "illegible_page"
    OUTDATED_REFERENCE = "outdated_reference"
    INCOMPLETE_PROCEDURE = "incomplete_procedure"
    POLICY_VIOLATION = "policy_violation"
    FORMATTING_DEFECT = "formatting_defect"
    OTHER = "other"


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class FindingStatus(StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"
    FALSE_POSITIVE = "false_positive"


# Leaving any of these states is a human decision, so it needs a review record as proof.
CLOSED_FINDING_STATUSES: frozenset[FindingStatus] = frozenset(
    {FindingStatus.RESOLVED, FindingStatus.DISMISSED, FindingStatus.FALSE_POSITIVE}
)


class DetectedBy(StrEnum):
    AUDITOR = "auditor"
    VERIFIER = "verifier"
    ANALYZER = "analyzer"
    HUMAN = "human"
    RULE = "rule"


class Finding(_Model):
    """A typed problem with mandatory evidence, so it can be checked and contested.

    `summary_key` and `resolution_key` are catalogue keys: a finding is translatable and cannot
    smuggle generated prose into the UI as an instruction. `summary` and `resolution_note` *are*
    document-derived or reviewer-written prose — stored and rendered, never logged, which is why
    both carry `repr=False`.
    """

    finding_id: Identifier
    type: FindingType
    severity: Severity
    status: FindingStatus
    summary_key: CatalogueKey
    evidence: tuple[Provenance, ...]
    confidence: float = Field(ge=0.0, le=1.0)
    detected_by: DetectedBy
    detected_at: datetime
    summary: Annotated[str, StringConstraints(max_length=1000)] | None = Field(
        default=None, repr=False
    )
    resolution_note: Annotated[str, StringConstraints(max_length=1000)] | None = Field(
        default=None, repr=False
    )
    claim_ids: tuple[Identifier, ...] = ()
    resolution_key: CatalogueKey | None = None
    requires_human_review: bool = False
    review_record_id: Identifier | None = None
    resolved_at: datetime | None = None

    @field_validator("evidence")
    @classmethod
    def _evidence_present(cls, value: tuple[Provenance, ...]) -> tuple[Provenance, ...]:
        # FieldInvariantError, not ValueError: a pydantic ValidationError echoes the rejected
        # input, and this model's input carries document prose.
        if not value:
            raise FieldInvariantError(
                "a finding must point at a page and a block to be contestable"
            )
        if len(value) > 32:
            raise FieldInvariantError("a finding may carry at most 32 evidence locations")
        return value

    @field_validator("claim_ids")
    @classmethod
    def _claim_ids_unique(cls, value: tuple[Identifier, ...]) -> tuple[Identifier, ...]:
        if len(set(value)) != len(value):
            raise FieldInvariantError("claim_ids must be unique")
        if len(value) > 32:
            raise FieldInvariantError("a finding may cite at most 32 claims")
        return value

    @property
    def is_closed(self) -> bool:
        return self.status in CLOSED_FINDING_STATUSES

    def log_fields(self) -> dict[str, Any]:
        """Identifiers, the type and counts. No summary, no note, no evidence text."""
        return {
            "finding_id": self.finding_id,
            "kind": self.type.value,
            "severity": self.severity.value,
            "state": self.status.value,
            "detected_by": self.detected_by.value,
            "evidence_count": len(self.evidence),
            "requires_human_review": self.requires_human_review,
        }


class FindingCounts(_Model):
    """What the Audit Center puts in its header. Counts only — no finding is summarised here."""

    total: int = Field(default=0, ge=0)
    open: int = Field(default=0, ge=0)
    closed: int = Field(default=0, ge=0)
    info: int = Field(default=0, ge=0)
    low: int = Field(default=0, ge=0)
    medium: int = Field(default=0, ge=0)
    high: int = Field(default=0, ge=0)
    critical: int = Field(default=0, ge=0)


class FindingPage(_Model):
    """`requires_human_review` is a floor: it is true if any finding raises it, never lowered."""

    run_id: Identifier
    items: tuple[Finding, ...] = ()
    counts: FindingCounts = FindingCounts()
    requires_human_review: bool = False
    next_cursor: str | None = None


# --- analysis: `GET /runs/{run_id}/analysis` -----------------------------------------------------
# Mirrors `packages/contracts/schemas/claim.json` and `AnalyzerOutput`
# (`services/worker-agent/agents/analyzer.py`).


class ClaimSupport(StrEnum):
    EXTRACTED = "extracted"
    INFERRED = "inferred"
    MISSING = "missing"


class MissingReason(StrEnum):
    NOT_PRESENT = "not_present"
    ILLEGIBLE = "illegible"
    PAGE_NEEDS_REVIEW = "page_needs_review"
    OUT_OF_SCOPE = "out_of_scope"
    RETRIEVAL_EMPTY = "retrieval_empty"
    ACCESS_DENIED = "access_denied"


class ProducedBy(StrEnum):
    ANALYZER = "analyzer"
    AUDITOR = "auditor"
    EDITOR = "editor"
    VERIFIER = "verifier"
    STRUCTURER = "structurer"
    HUMAN = "human"


class Verification(StrEnum):
    UNVERIFIED = "unverified"
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"


class Claim(_Model):
    """One atomic, checkable statement. `citations` is non-empty in every case, `missing` included.

    `support` is load-bearing: an inferred claim may never be rendered as extracted, so the
    three-way marker travels with the claim to the browser rather than being flattened to a
    boolean. The invariants are enforced where the claim is produced (`agents/analyzer.py`); this
    plane carries them on the wire and refuses the two combinations that would mislead a reader —
    a `missing` claim holding a value, and an `inferred` claim with no basis.
    """

    claim_id: Identifier
    field_key: FieldKey
    support: ClaimSupport
    citations: tuple[Provenance, ...]
    confidence: float = Field(ge=0.0, le=1.0)
    produced_by: ProducedBy
    statement: Annotated[str, StringConstraints(max_length=2000)] | None = Field(
        default=None, repr=False
    )
    value: str | float | bool | None = Field(default=None, repr=False)
    unit: Annotated[str, StringConstraints(max_length=32)] | None = None
    language: LanguageTag | None = None
    inference_basis: (
        Annotated[str, StringConstraints(max_length=64, pattern=r"^[a-z0-9._-]+$")] | None
    ) = None
    premise_claim_ids: tuple[Identifier, ...] = ()
    missing_reason: MissingReason | None = None
    verification: Verification = Verification.UNVERIFIED
    sensitivity: Annotated[str, StringConstraints(max_length=32)] | None = None
    created_at: datetime | None = None

    @field_validator("citations")
    @classmethod
    def _citations_present(cls, value: tuple[Provenance, ...]) -> tuple[Provenance, ...]:
        if not value:
            raise FieldInvariantError("a claim must carry at least one citation")
        if len(value) > 32:
            raise FieldInvariantError("a claim may carry at most 32 citations")
        return value


class AnalysisCoverage(_Model):
    """Every requested key lands in exactly one bucket. A key in none of them is an omission."""

    requested: int = Field(default=0, ge=0)
    extracted: int = Field(default=0, ge=0)
    inferred: int = Field(default=0, ge=0)
    missing: int = Field(default=0, ge=0)
    pages_examined: int = Field(default=0, ge=0)
    pages_needing_review: int = Field(default=0, ge=0)
    out_of_scope_dropped: int = Field(default=0, ge=0)
    inference_suppressed: int = Field(default=0, ge=0)


class Analysis(_Model):
    """The Analyzer's output for one run: claims with their support, and the coverage report.

    There is no `summary` field and no `entities` field, deliberately. `AnalyzerOutput` produces
    claims and coverage and nothing else; a summary here would be prose this plane invented, and
    an entity list would be a second, uncited view of the same claims. The Analysis Center renders
    the claims grouped by `field_key`, which is what makes every line on it traceable to a block.
    """

    run_id: Identifier
    claims: tuple[Claim, ...] = ()
    coverage: AnalysisCoverage = AnalysisCoverage()
    language: LanguageTag | None = None
    generated_at: datetime


# --- the report patch: where a human decision enters the record ---------------------------------
#
# Four properties this vocabulary has to have, and how each is obtained from the SHAPE rather than
# from a check that could be forgotten:
#
# 1. **A reviewer cannot invent a citation.** There is no `citations` field and no `body` field
#    anywhere in a request model below — the only verbs are accept and reject. `agents/editor.py`
#    receives claims and never passages, so it cannot invent support either; between the two,
#    every citation in the record traces to a claim that traces to a block.
# 2. **A rejected block stays in the record.** A decision never removes a section. The new version
#    carries the same sections with `rejected` against one of them, so "what did the reviewer turn
#    down, and why" is answerable a year later.
# 3. **Every decision is attributable.** `decided_by` / `decided_at` are stamped by the route from
#    the request context, never read from the body, and a patched or restored version without them
#    is refused by `_attribution_required` below.
# 4. **Versions are append-only.** A patch and a restore both produce `head + 1`. A restore copies
#    an earlier version's decisions forward into a new one; it does not rewind, so the version it
#    supersedes stays readable.


class BlockDecision(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    PENDING = "pending"


class ReportVersionOrigin(StrEnum):
    GENERATED = "generated"  # written by the run; no human decision in it
    PATCHED = "patched"
    RESTORED = "restored"


class BlockPatch(_Model):
    """One reviewer decision about one section. No body, no citations — by construction."""

    section_id: Identifier
    decision: Literal[BlockDecision.ACCEPTED, BlockDecision.REJECTED]
    # A key, not free text: the audit journal must not carry an echo of document content.
    reason_key: CatalogueKey
    note: Annotated[str, StringConstraints(max_length=1000)] | None = Field(
        default=None, repr=False
    )


class ReportPatchRequest(_Model):
    """`base_version` is the version the reviewer was shown.

    It is required, and a mismatch against the head is a 409 rather than a merge: two reviewers
    deciding on different texts of the same section must not have one silently overwrite the
    other.
    """

    base_version: int = Field(ge=1)
    decisions: tuple[BlockPatch, ...]
    reason_key: CatalogueKey
    note: Annotated[str, StringConstraints(max_length=1000)] | None = Field(
        default=None, repr=False
    )

    @field_validator("decisions")
    @classmethod
    def _decisions_valid(cls, value: tuple[BlockPatch, ...]) -> tuple[BlockPatch, ...]:
        if not value:
            raise FieldInvariantError("a patch must carry at least one decision")
        if len(value) > 64:
            raise FieldInvariantError("a patch is capped at 64 decisions")
        ids = [item.section_id for item in value]
        if len(set(ids)) != len(ids):
            # Two decisions about one section in one patch have no defined winner.
            raise FieldInvariantError("section_id must appear at most once in a patch")
        return value


class ReportRestoreRequest(_Model):
    """Restore an earlier version by appending a copy of it, never by rewinding the head."""

    target_version: int = Field(ge=1)
    reason_key: CatalogueKey
    note: Annotated[str, StringConstraints(max_length=1000)] | None = Field(
        default=None, repr=False
    )


class BlockDecisionState(_Model):
    """The decision standing against one section in one version, with who made it and when."""

    section_id: Identifier
    decision: BlockDecision = BlockDecision.PENDING
    reason_key: CatalogueKey | None = None
    note: Annotated[str, StringConstraints(max_length=1000)] | None = Field(
        default=None, repr=False
    )
    # Pseudonymous subject id from the request context. Absent only while `pending`.
    decided_by: Identifier | None = None
    decided_at: datetime | None = None

    @property
    def excluded_from_export(self) -> bool:
        """A rejected section is kept in the record and kept out of the artefact."""
        return self.decision is BlockDecision.REJECTED


class ReportVersion(_Model):
    """One immutable version of a report, plus the decisions standing against its sections."""

    run_id: Identifier
    version: int = Field(ge=1)
    origin: ReportVersionOrigin
    report: Report
    decisions: tuple[BlockDecisionState, ...] = ()
    created_at: datetime
    # `None` only for version 1, which the run generated.
    parent_version: int | None = Field(default=None, ge=1)
    restored_from: int | None = Field(default=None, ge=1)
    decided_by: Identifier | None = None
    reason_key: CatalogueKey | None = None
    note: Annotated[str, StringConstraints(max_length=1000)] | None = Field(
        default=None, repr=False
    )
    patch_id: Identifier | None = None

    @model_validator(mode="after")
    def _attribution_required(self) -> ReportVersion:
        """A human decision in the record names the human, or it is not a record.

        `decided_by` is stamped by the route from the request context, so this cannot be
        satisfied by a client; what it catches is a *server* path that forgot to stamp it, which
        is the way an unattributable decision would realistically get written.
        """
        if self.parent_version is None and self.version != 1:
            raise FieldInvariantError(
                "only version 1 has no parent", run_id=self.run_id, version=self.version
            )
        if self.origin is ReportVersionOrigin.GENERATED:
            if self.parent_version is not None or self.restored_from is not None:
                raise FieldInvariantError(
                    "a generated version descends from nothing",
                    run_id=self.run_id,
                    version=self.version,
                )
            return self
        if not self.decided_by:
            raise FieldInvariantError(
                "a patched or restored version must name who decided it",
                run_id=self.run_id,
                version=self.version,
            )
        if self.parent_version is None:
            raise FieldInvariantError(
                "a patched or restored version descends from one it supersedes",
                run_id=self.run_id,
                version=self.version,
            )
        # `restored_from` is set exactly when the origin is a restore: a patch that claimed one
        # would read as a restore in the history, and a restore without one names no source.
        restored = self.origin is ReportVersionOrigin.RESTORED
        if restored != (self.restored_from is not None):
            raise FieldInvariantError(
                "restored_from is set exactly when the origin is a restore",
                run_id=self.run_id,
                version=self.version,
                origin=self.origin.value,
            )
        if self.restored_from is not None and self.restored_from >= self.version:
            raise FieldInvariantError(
                "a restore names an earlier version", run_id=self.run_id, version=self.version
            )
        return self

    @property
    def accepted_section_ids(self) -> tuple[str, ...]:
        return tuple(
            state.section_id for state in self.decisions if state.decision is BlockDecision.ACCEPTED
        )

    @property
    def rejected_section_ids(self) -> tuple[str, ...]:
        return tuple(
            state.section_id for state in self.decisions if state.decision is BlockDecision.REJECTED
        )

    def log_fields(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "version": self.version,
            "origin": self.origin.value,
            "parent_version": self.parent_version,
            "restored_from": self.restored_from,
            "section_count": len(self.report.sections),
            "accepted_count": len(self.accepted_section_ids),
            "rejected_count": len(self.rejected_section_ids),
        }


class ReportVersionSummary(_Model):
    """A version without its bodies, so the history list is cheap and leaks no prose."""

    version: int = Field(ge=1)
    origin: ReportVersionOrigin
    created_at: datetime
    parent_version: int | None = Field(default=None, ge=1)
    restored_from: int | None = Field(default=None, ge=1)
    decided_by: Identifier | None = None
    reason_key: CatalogueKey | None = None
    accepted_count: int = Field(default=0, ge=0)
    rejected_count: int = Field(default=0, ge=0)
    pending_count: int = Field(default=0, ge=0)


class ReportHistory(_Model):
    run_id: Identifier
    head: int = Field(ge=1)
    items: tuple[ReportVersionSummary, ...] = ()


class ExportFormat(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    JSON = "json"
    CSV = "csv"


class ExportTheme(StrEnum):
    """The PDF look (`ExportTheme` in api-v1.yaml). Ignored by docx, json and csv."""

    CLASSIQUE = "classique"
    MODERNE = "moderne"
    RAPPORT = "rapport"
    # The uploaded PDF's own pages, a note on each cited page, the report appended.
    ORIGINAL = "original"


class ExportRequest(_Model):
    run_id: Identifier
    format: ExportFormat
    include_citations: bool = True
    locale: Annotated[str, StringConstraints(pattern=r"^[a-z]{2}(-[A-Z]{2})?$")] | None = None
    theme: ExportTheme = ExportTheme.CLASSIQUE


__all__ = [
    "CLOSED_FINDING_STATUSES",
    "Analysis",
    "AnalysisCoverage",
    "BlockDecision",
    "BlockDecisionState",
    "BlockPatch",
    "CatalogueKey",
    "Claim",
    "ClaimSupport",
    "DetectedBy",
    "ErrorEnvelope",
    "ExportFormat",
    "ExportRequest",
    "ExportTheme",
    "FieldKey",
    "Finding",
    "FindingCounts",
    "FindingPage",
    "FindingStatus",
    "FindingType",
    "I18nKey",
    "Job",
    "JobPage",
    "JobRequest",
    "LanguageTag",
    "MissingReason",
    "ProducedBy",
    "Report",
    "ReportHistory",
    "ReportPatchRequest",
    "ReportRestoreRequest",
    "ReportSection",
    "ReportVersion",
    "ReportVersionOrigin",
    "ReportVersionSummary",
    "ReviewDecision",
    "ReviewVerdict",
    "Run",
    "RunState",
    "SectionStatus",
    "Severity",
    "Verification",
]

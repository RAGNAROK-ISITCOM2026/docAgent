"""The `export.jobs` consumer: the missing half of the export path.

`POST /exports` already creates a job (`api/app/jobs/router.py:201`) and `api/app/jobs/routing.py`
already routes it to a queue. Until now nothing read that queue, while every piece behind it —
`build_export_document`, the four renderers, `build_manifest` — was built and tested with no
importer outside its own tests. This module is the consumer that joins them, in the one order
that is safe:

    assert_export_allowed(pre)  ->  build_export_document  ->  renderer  ->  build_manifest

Each arrow is a gate, not a step:

* `assert_export_allowed` proves the caller may export **every** source version the result rests
  on, and fails closed on all three branches — denied, frozen (art. 18/21), or simply unanswered.
  `build_export_document` runs it again on the sources actually assembled. It is never bypassed
  and there is no flag that skips it.
* `build_export_document` proves every claim resolves to a complete citation and that the whole
  thing fits inside `ExportLimits`. An export that lost its provenance is indistinguishable from
  an invented one, so that is an error, never a dropped reference.
* `build_manifest` refuses to exist without a passing validation record and an *approving* review
  record. That is where ADR 0013 is enforced on this path: no approval, no manifest, no export.

The message carries references only. The report, its citations and the user's question are read
through the injected `ExportResultPort`; they never travel on the bus.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Final, Protocol, Self, runtime_checkable

from docagent_shared.context import RequestContext
from docagent_shared.errors import AuthorizationError, DocAgentError, TenantIsolationError
from docagent_shared.ids import RunId, TenantId
from docagent_shared.ports import ClockPort, LoggerPort
from docagent_shared.report import Report
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import (
    CitationResolutionError,
    ExportBudgetError,
    ExportError,
    ExportForbiddenError,
    RendererUnavailableError,
)
from .manifest import ExportManifest, ReviewRecord, ValidationRecord, build_manifest
from .model import (
    DEFAULT_THEME,
    ExportAclPort,
    ExportDocument,
    ExportFormat,
    ExportLimits,
    ExportTheme,
    assert_export_allowed,
    build_export_document,
)
from .renderers import (
    ExportProof,
    RenderedArtifact,
    SourceDocument,
    render_csv,
    render_docx,
    render_json,
    render_original_pdf,
    render_pdf,
)

CONTRACT_VERSION: Final = "1.0.0"
# The queue the API's publisher declares and binds: exchange `docagent.agent.v1`, routing key
# `export.render` (`api/app/jobs/routing.py`, `scripts/broker-topology.sh`). It was
# "docagent.export.jobs", bound to nothing, so a worker on the default consumed an empty queue.
DEFAULT_QUEUE: Final = "export.render"
# Matches the agent consumer's default. Long enough not to spin, short enough that a SIGTERM
# is observed promptly.
DEFAULT_POLL_TIMEOUT_SECONDS: Final = 5.0

# Mirrors `_queue-envelope.json#/$defs/noContentFields` and `orchestrator/runs.py`. A producer
# that adds one of these is broken; the delivery dead-letters and the value is never read.
FORBIDDEN_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "text",
        "content",
        "body",
        "excerpt",
        "passage",
        "passages",
        "prompt",
        "response",
        "completion",
        "question",
        "filename",
        "file_name",
        "email",
        "subject_text",
        "ocr_text",
        "report",
        "sections",
    }
)

_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]+$")
_LOCALE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")


class ExportJobError(ExportError):
    """An `export.jobs` delivery broke its contract. Never requeued: a replay replays the bug.

    Carries field names and error types only. A pydantic ValidationError message echoes the
    rejected input, which on this queue could be a reference or a locale a caller controls.
    """

    code: ClassVar[str] = "export_job_contract_violation"


class ExportResultUnavailable(ExportError):
    """The validated result behind `result_ref` could not be read. Transient: retryable."""

    code: ClassVar[str] = "export_result_unavailable"


class ExportSinkUnavailable(ExportError):
    """The artifact store refused or could not be reached. Transient: retryable.

    Deliberately distinct from a refusal to *render*: nothing is wrong with the export, so the
    delivery goes back to the durable queue rather than to the DLQ.
    """

    code: ClassVar[str] = "export_sink_unavailable"


# A policy refusal, a lost citation, a budget breach or an unavailable renderer. Replaying any of
# these reproduces the same outcome, so the delivery dead-letters for an operator to look at.
TERMINAL_ERRORS: tuple[type[DocAgentError], ...] = (
    AuthorizationError,
    TenantIsolationError,
    ExportForbiddenError,
    CitationResolutionError,
    ExportBudgetError,
    RendererUnavailableError,
    ExportJobError,
)

RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {ExportResultUnavailable.code, ExportSinkUnavailable.code}
)


def _reject_content_fields(payload: Mapping[str, Any], *, where: str) -> None:
    present = sorted(FORBIDDEN_FIELDS.intersection(payload))
    if present:
        # Field names only. The values are deliberately not read, not logged, not echoed.
        raise ExportJobError(
            "export job carries forbidden content fields",
            location=where,
            forbidden_fields=present,
        )


class ExportIdentity(BaseModel):
    """`schemas/common/identity.json`: for security and audit only, never to score a person."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    correlation_id: str
    run_id: str
    user_id: str | None = None
    service_id: str | None = None
    job_id: str | None = None
    acl_version: str | None = None

    @field_validator("tenant_id", "run_id", "job_id")
    @classmethod
    def _id_shape(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not _ID_RE.match(value) or len(value) > 64:
            raise ValueError("must match ^[A-Za-z0-9_-]+$ and be at most 64 characters")
        return value

    @field_validator("correlation_id")
    @classmethod
    def _correlation_length(cls, value: str) -> str:
        if not 8 <= len(value) <= 64:
            raise ValueError("correlation_id must be 8..64 characters")
        return value

    @field_validator("user_id", "service_id")
    @classmethod
    def _no_email(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not value.strip():
            raise ValueError("must be a non-empty identifier")
        if "@" in value:
            # identity.json: a pseudonymous reference, never an email address.
            raise ValueError("must be a pseudonymous reference, not an email address")
        return value

    @model_validator(mode="after")
    def _exactly_one_caller(self) -> Self:
        if (self.user_id is None) == (self.service_id is None):
            raise ValueError("exactly one of user_id or service_id must be set")
        return self

    def log_fields(self) -> dict[str, object]:
        """Identifier-only. `user_id` is omitted: in some deployments it is an email."""
        return {
            "tenant_id": self.tenant_id,
            "correlation_id": self.correlation_id,
            "run_id": self.run_id,
            "job_id": self.job_id,
            "caller_kind": "service" if self.service_id else "user",
        }


class ExportSettings(BaseModel):
    """The requester's options. Note what is *not* here: nothing that relaxes a gate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    include_citations: bool = True
    locale: str = "en"
    redact_sensitive: bool = False
    # `queues/export.jobs.json#settings.theme`; absent means classique. A look only: an unknown
    # value is a contract breach (dead-lettered), never a silent default.
    theme: ExportTheme = DEFAULT_THEME

    @field_validator("locale")
    @classmethod
    def _locale_shape(cls, value: str) -> str:
        if not _LOCALE_RE.match(value):
            raise ValueError("locale must match ^[a-z]{2}(-[A-Z]{2})?$")
        return value

    @field_validator("include_citations")
    @classmethod
    def _citations_are_not_optional(cls, value: bool) -> bool:
        if not value:
            # The contract defaults this to true and calls an export without provenance "not a
            # DocAgent export". `build_export_document` refuses it as well; refusing here means
            # the delivery dead-letters with a contract code instead of a render failure.
            raise ValueError("include_citations cannot be false")
        return value

    def log_fields(self) -> dict[str, object]:
        return {"locale": self.locale, "theme": self.theme.value}


class ExportJob(BaseModel):
    """One `export.jobs` delivery. References only: no report, no section, no question."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    identity: ExportIdentity
    result_ref: str = Field(min_length=1, max_length=128)
    format: ExportFormat
    attempt: int = Field(ge=1)
    settings: ExportSettings = ExportSettings()
    review_record_id: str | None = Field(default=None, min_length=1, max_length=64)
    # Which version of this export is being produced. 1-based, and the producer owns the counter:
    # only the party that records exports knows how many this export_id already has, and this
    # worker holds no durable store to count them in.
    #
    # It defaults to 1 and it is NOT the same thing as `attempt`. `attempt` is how many times
    # this delivery has been tried; `export_version` is how many distinct artefacts exist for the
    # export. Measured consequence of it being absent: `build_manifest`'s own default put every
    # artefact at `v1`, the sink's no-silent-overwrite rule then refused the second one, and the
    # refusal is `export_sink_unavailable` -- a RETRYABLE code -- so a legitimate re-export
    # requeued until its attempt budget dead-lettered it, logging what looks like a flaky store.
    export_version: int = Field(default=1, ge=1, le=10_000)

    @field_validator("result_ref")
    @classmethod
    def _result_ref_is_a_reference(cls, value: str) -> str:
        # A URL here is a credential or an SSRF target on the bus. Stored references only.
        if "://" in value or value.lower().startswith(("http", "s3:", "//")):
            raise ValueError("result_ref must be a stored-result reference, not a URL")
        return value

    @property
    def run_id(self) -> RunId:
        return RunId(self.identity.run_id)

    @property
    def tenant_id(self) -> TenantId:
        return TenantId(self.identity.tenant_id)

    @property
    def export_id(self) -> str:
        """The idempotency key of the whole delivery.

        The export *job* id is the export id: one accepted `POST /exports` is one export. Reusing
        the run id instead would make a second export of the same run collide with the first.
        `export.jobs.json` leaves `job_id` optional for calls that carry no job, so a delivery
        without one is refused rather than given a synthetic id.
        """
        if not self.identity.job_id:
            raise ExportJobError("export job carries no job_id to use as its export id")
        return self.identity.job_id

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> Self:
        """Parse a decoded message. Raises ExportJobError, which never echoes input values."""
        if not isinstance(payload, Mapping):
            raise ExportJobError("export job must be a JSON object")
        _reject_content_fields(payload, where="root")
        for nested in ("identity", "settings"):
            section = payload.get(nested)
            if isinstance(section, Mapping):
                _reject_content_fields(section, where=nested)
        try:
            return cls.model_validate(dict(payload))
        except ExportJobError:
            raise
        except Exception as exc:  # noqa: BLE001 - any validator error must become
            # ExportJobError; pydantic's own message echoes the rejected input.
            raise ExportJobError(
                "export job failed the export.jobs contract",
                invalid_fields=_error_locations(exc),
            ) from None  # `from None`: the original message quotes the rejected input.

    @classmethod
    def from_bytes(cls, raw: bytes) -> Self:
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ExportJobError("export job is not valid UTF-8 JSON") from None
        if not isinstance(decoded, Mapping):
            raise ExportJobError("export job must be a JSON object")
        return cls.from_payload(decoded)

    def log_fields(self) -> dict[str, object]:
        return self.identity.log_fields() | {
            "result_ref": self.result_ref,
            "format": self.format.value,
            "attempt": self.attempt,
            "review_record_id": self.review_record_id,
            "locale": self.settings.locale,
            "theme": self.settings.theme.value,
        }


def _proof_of(result: ExportResult) -> ExportProof:
    """The proof the PDF prints: identifiers, the decision and its time, the validation verdict."""
    return ExportProof(
        review_record_id=result.review.review_record_id,
        decision=result.review.decision,
        decided_at=result.review.decided_at,
        validation_schema_id=result.validation.schema_id,
        validation_valid=result.validation.valid,
        validated_at=result.validation.validated_at,
    )


def _error_locations(exc: Exception) -> list[str]:
    """Field paths and error types from a validation failure — never messages, never inputs."""
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return []
    out: list[str] = []
    try:
        for error in errors():
            location = ".".join(str(part) for part in error.get("loc", ())) or "<root>"
            out.append(f"{location}:{error.get('type', 'invalid')}")
    except Exception:  # noqa: BLE001 - log fields are best effort; a malformed errors() payload
        # must not escape as an exception carrying input values.
        return []
    return sorted(set(out))


# --------------------------------------------------------------------------- ports


class ExportResult(BaseModel):
    """The validated, reviewed result behind `result_ref`, as the API hands it over.

    The three records travel together on purpose: a report with no validation record and no
    approving review is not exportable, and `build_manifest` is what enforces that. Fetching them
    separately would allow a code path that holds a report but not its proof.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    report: Report = Field(repr=False)  # holds section bodies: personal data
    validation: ValidationRecord
    review: ReviewRecord
    ctx: RequestContext

    def log_fields(self) -> dict[str, object]:
        return {
            **self.ctx.log_fields(),
            "section_count": len(self.report.sections),
            "review_record_id": self.review.review_record_id,
            "structure_id": self.report.structure.structure_id,
        }


@runtime_checkable
class ExportResultPort(Protocol):
    """Reads the validated result. PostgreSQL stays the source of truth.

    Raises `ExportResultUnavailable` when it cannot be read (transient, retried); an
    authorization refusal must surface as `AuthorizationError`, which is a verdict and is never
    retried.
    """

    def fetch(
        self, result_ref: str, *, export_id: str, run_id: RunId, tenant_id: TenantId
    ) -> ExportResult: ...


@runtime_checkable
class ArtifactSinkPort(Protocol):
    """Writes the artifact and its manifest to immutable, versioned object keys.

    **The key is `manifest.artifacts[i].path`.** This docstring used to say
    "`manifest.artifact_key()` builds the key", and that method does not exist on
    `ExportManifest` — `manifest.artifact_key` is a module-level *function* in `manifest.py`
    taking five keyword arguments, which `build_manifest` has already called for every artifact.
    An implementer following the old sentence gets an `AttributeError`, and `put`'s caller wraps
    every non-`ExportError` into `ExportSinkUnavailable` — a *retryable* code — so the mistake
    reads as a flaky object store and the delivery is requeued forever. Found by writing an
    adapter against it.

    `path` is `exports/{tenant_id}/{run_id}/{export_id}/v{export_version}/export.{ext}`,
    1-based, and the sink is what must refuse to overwrite one. The no-silent-overwrite rule
    lives on this side of the port because only the store knows whether a key already exists.
    """

    def put(
        self, manifest: ExportManifest, artifact: RenderedArtifact, *, ctx: RequestContext
    ) -> None: ...


class QueueMessage(BaseModel):
    """One `export.jobs` delivery. `body` is raw JSON: references only, never content."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    delivery_tag: str
    body: bytes = Field(repr=False)
    redelivered: bool = False


@runtime_checkable
class ConsumerPort(Protocol):
    """The broker, structurally. Declared here rather than imported from `orchestrator.ports`.

    `orchestrator.nodes.default_ports` imports `export.report`, so a module-level import in the
    other direction would close a package cycle. The two are the same three methods by design --
    `orchestrator.adapters.AmqpConsumer` satisfies both without knowing either exists, which is
    what a structural Protocol is for -- and this module already declares its own result, sink
    and ledger ports rather than reaching across the unit for them.
    """

    def next_message(self, *, timeout_seconds: float) -> QueueMessage | None: ...

    def ack(self, delivery_tag: str) -> None: ...

    def nack(self, delivery_tag: str, *, requeue: bool) -> None: ...


@runtime_checkable
class ExportLedgerPort(Protocol):
    """Idempotency on `export_id`, owned by PostgreSQL. Same contract as `RunLedgerPort`.

    `claim` returns False when this export has already reached a terminal state, so a redelivery
    is acknowledged instead of producing a second artifact for the same export version.
    """

    def claim(self, export_id: str, *, tenant_id: TenantId, attempt: int) -> bool: ...

    def finish(
        self, export_id: str, *, tenant_id: TenantId, failed: bool, failure_code: str | None
    ) -> None: ...


@runtime_checkable
class ExportSourcePort(Protocol):
    """Reads the run's original upload for the `original` theme, through the API.

    The worker holds no object-store credential, so the API resolves export -> run -> document,
    checks the requester's ACL before and after the read, and serves only a readable PDF.
    Raises `ExportResultUnavailable` when transient, `ExportForbiddenError` when the source is not
    readable for the requester, and `RendererUnavailableError` when it cannot carry the theme.
    """

    def fetch(self, *, export_id: str, run_id: RunId, tenant_id: TenantId) -> SourceDocument: ...


# --------------------------------------------------------------------------- rendering


def renderer_for(
    document: ExportDocument,
    fmt: ExportFormat,
    *,
    theme: ExportTheme = DEFAULT_THEME,
    proof: ExportProof | None = None,
    source: SourceDocument | None = None,
) -> RenderedArtifact:
    """Dispatch to the one renderer for this format and theme. Refuses loudly; never substitutes.

    Arabic and every non-cp1252 script now render: the PDF engine is WeasyPrint (ADR 0022), which
    shapes, applies bidi and embeds its fonts. What is still refused, each with
    `RendererUnavailableError` and a stable `reason`: an engine that is not installed, and the
    `original` theme without a PDF source. Neither falls back to another look, because a document
    that looks different from the one asked for is a wrong export that reads as a success.
    `theme` is a PDF concern; DOCX, JSON and CSV ignore it.
    """
    match fmt:
        case ExportFormat.PDF if theme is ExportTheme.ORIGINAL:
            if source is None:
                raise RendererUnavailableError(
                    "the original theme needs the source document",
                    theme=theme.value,
                    required_capability="source_document",
                    available_alternative=DEFAULT_THEME.value,
                )
            return render_original_pdf(document, source, proof=proof)
        case ExportFormat.PDF:
            return render_pdf(document, theme=theme, proof=proof)
        case ExportFormat.DOCX:
            return render_docx(document)
        case ExportFormat.JSON:
            return render_json(document)
        case ExportFormat.CSV:
            return render_csv(document)
    raise RendererUnavailableError("unknown export format", format=str(fmt))


@dataclass(frozen=True, slots=True)
class ExportOutcome:
    """What the worker decided about one delivery, and what the broker should do with it."""

    failed: bool
    error_code: str | None
    requeue: bool
    duplicate: bool = False
    manifest: ExportManifest | None = None

    def log_fields(self) -> dict[str, object]:
        fields: dict[str, object] = {
            "status": "failed" if self.failed else "succeeded",
            "error_code": self.error_code,
            "requeue": self.requeue,
            "duplicate": self.duplicate,
        }
        if self.manifest is not None:
            fields |= self.manifest.log_fields()
        return fields


class ExportJobWorker:
    """Consumes one `export.jobs` delivery at a time, idempotent on `export_id`.

    ack on a decided outcome, nack+requeue on a transient failure, nack without requeue (DLQ) on
    a contract breach or a policy refusal — the same classification `AgentRunWorker` uses, for
    the same reason: replaying a verdict reproduces the verdict.
    """

    def __init__(
        self,
        *,
        results: ExportResultPort,
        acl: ExportAclPort,
        sink: ArtifactSinkPort,
        ledger: ExportLedgerPort,
        logger: LoggerPort,
        clock: ClockPort,
        limits: ExportLimits | None = None,
        max_attempts: int = 3,
        poll_timeout_seconds: float = DEFAULT_POLL_TIMEOUT_SECONDS,
        sources: ExportSourcePort | None = None,
    ) -> None:
        self._results = results
        # Optional: without it the `original` theme refuses, every other export is unaffected.
        self._sources = sources
        self._acl = acl
        self._sink = sink
        self._ledger = ledger
        self._logger = logger
        self._clock = clock
        self._limits = limits or ExportLimits()
        self._max_attempts = max(1, max_attempts)
        self._poll_timeout_seconds = (
            poll_timeout_seconds if poll_timeout_seconds > 0 else DEFAULT_POLL_TIMEOUT_SECONDS
        )
        # A signal finishes the delivery in flight; it never abandons a half-written artifact.
        self._stop = threading.Event()
        self.exports_done = 0
        self.exports_failed = 0

    # ------------------------------------------------------------------ one export

    def execute(self, job: ExportJob) -> ExportManifest:
        """Render one export. Raises; the caller classifies. Every gate is on this path."""
        result = self._results.fetch(
            job.result_ref, export_id=job.export_id, run_id=job.run_id, tenant_id=job.tenant_id
        )
        ctx = result.ctx
        if ctx.tenant_id != job.tenant_id:
            # The stored result belongs to another tenant. A verdict, never a retry.
            raise TenantIsolationError(
                "stored export result is not the requesting tenant's",
                tenant_id=job.tenant_id,
                corpus_id=ctx.corpus_id,
                correlation_id=ctx.correlation_id,
            )
        if job.review_record_id and job.review_record_id != result.review.review_record_id:
            # The message names an approval the stored result does not carry. Refused rather than
            # resolved in either direction: this is exactly the substitution ADR 0013 forbids.
            raise ExportForbiddenError(
                "export job names a review record the stored result does not carry",
                stage="review",
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
            )

        # Gate 1. The caller may export every source version the result rests on — checked before
        # anything is assembled. `build_export_document` runs it again on what was assembled.
        declared = tuple(
            provenance for section in result.report.sections for provenance in section.citations
        )
        assert_export_allowed(declared, ctx=ctx, acl=self._acl, stage="job")

        # Gate 2. Every claim resolves to a complete citation, and the whole is inside bounds.
        document = build_export_document(
            result.report,
            ctx=ctx,
            acl=self._acl,
            logger=self._logger,
            limits=self._limits,
            locale=job.settings.locale,
            include_citations=job.settings.include_citations,
        )

        artifact = renderer_for(
            document,
            job.format,
            theme=job.settings.theme,
            proof=_proof_of(result),
            source=self._source_for(job),
        )

        # Gate 3. No passing validation and no approving review => no manifest => no export.
        manifest = build_manifest(
            document,
            (artifact,),
            ctx=ctx,
            clock=self._clock,
            logger=self._logger,
            export_id=job.export_id,
            # Passed, not left to `build_manifest`'s default: that default pinned every artefact
            # of every export at `v1`, which the sink's no-overwrite rule then had to refuse.
            export_version=job.export_version,
            contract_version=CONTRACT_VERSION,
            validation=result.validation,
            review=result.review,
        )

        # Last, and only now: the bytes leave. Writing before the manifest exists would put an
        # artifact in the store that no audit record describes.
        try:
            self._sink.put(manifest, artifact, ctx=ctx)
        except ExportError:
            raise
        except Exception as exc:  # noqa: BLE001 - a store client message can quote a key or a
            # credential, so only the class name travels.
            raise ExportSinkUnavailable(
                "artifact store unavailable", error_class=type(exc).__name__
            ) from None

        # Merged into one dict rather than splatted: the three projections overlap on
        # `tenant_id`, `run_id` and `format`, and `**a, **b` on overlapping keys is a TypeError.
        # The manifest's values win, because the manifest is the audit record.
        self._logger.info(
            "export.rendered",
            **(job.log_fields() | artifact.log_fields() | manifest.log_fields()),
        )
        return manifest

    def _source_for(self, job: ExportJob) -> SourceDocument | None:
        """The original upload, read only when the `original` PDF theme needs it.

        Called after both ACL gates, so a refused export never causes a source read. The API
        re-checks the requester's ACL on its side as well; this worker never decides it.
        """
        if job.format is not ExportFormat.PDF or job.settings.theme is not ExportTheme.ORIGINAL:
            return None
        if self._sources is None:
            return None  # renderer_for refuses with the alternative named
        return self._sources.fetch(
            export_id=job.export_id, run_id=job.run_id, tenant_id=job.tenant_id
        )

    # ------------------------------------------------------------- one delivery

    def handle_job(self, job: ExportJob) -> ExportOutcome:
        """Claim, render, classify.

        A settled export is written to the ledger, which makes a later redelivery a duplicate. An
        export that goes back to the durable queue keeps its claim open instead, exactly as
        `AgentRunWorker.handle_job` does: writing a terminal row for a delivery about to be
        requeued would make `claim()` refuse the retry and silently drop it.
        """
        try:
            export_id = job.export_id
        except ExportJobError as exc:
            self.exports_failed += 1
            self._logger.error("export.rejected", **job.identity.log_fields(), error_code=exc.code)
            return ExportOutcome(failed=True, error_code=exc.code, requeue=False)

        try:
            claimed = self._ledger.claim(export_id, tenant_id=job.tenant_id, attempt=job.attempt)
        except Exception:  # noqa: BLE001 - without a claim this delivery cannot run safely, so
            # it returns to the queue as back-pressure rather than ending the consume loop.
            self._logger.error(
                "export.ledger_unavailable", **job.log_fields(), error_code="ledger_unavailable"
            )
            return ExportOutcome(failed=True, error_code="ledger_unavailable", requeue=True)

        if not claimed:
            # Already terminal: acknowledge the redelivery rather than write a second artifact.
            self._logger.info("export.duplicate_skipped", **job.log_fields())
            return ExportOutcome(failed=False, error_code=None, requeue=False, duplicate=True)

        outcome = self._execute_classified(job)

        if not outcome.requeue:
            try:
                self._ledger.finish(
                    export_id,
                    tenant_id=job.tenant_id,
                    failed=outcome.failed,
                    failure_code=outcome.error_code,
                )
            except Exception:  # noqa: BLE001 - if the ledger cannot be written the export must
                # come back, not be reported as settled.
                self._logger.error(
                    "export.ledger_unavailable",
                    **job.log_fields(),
                    error_code="ledger_unavailable",
                )
                return ExportOutcome(failed=True, error_code="ledger_unavailable", requeue=True)

        if outcome.failed:
            self.exports_failed += 1
        else:
            self.exports_done += 1
        return outcome

    def _execute_classified(self, job: ExportJob) -> ExportOutcome:
        try:
            manifest = self.execute(job)
        except TERMINAL_ERRORS as exc:
            # A verdict or a packaging fault: never retried. Code only — an exception message can
            # echo a section body or a citation.
            self._logger.error("export.refused", **job.log_fields(), error_code=exc.code)
            return ExportOutcome(failed=True, error_code=exc.code, requeue=False)
        except DocAgentError as exc:
            retry = exc.code in RETRYABLE_ERROR_CODES and job.attempt < self._max_attempts
            self._logger.warn(
                "export.failed", **job.log_fields(), error_code=exc.code, will_retry=retry
            )
            return ExportOutcome(failed=True, error_code=exc.code, requeue=retry)
        except Exception as exc:  # noqa: BLE001 - last line of defence for one delivery.
            self._logger.error(
                "export.failed",
                **job.log_fields(),
                error_code="unhandled_export_error",
                error_class=type(exc).__name__,
            )
            return ExportOutcome(failed=True, error_code="unhandled_export_error", requeue=False)
        return ExportOutcome(failed=False, error_code=None, requeue=False, manifest=manifest)

    def handle_message(self, body: bytes, *, redelivered: bool = False) -> ExportOutcome:
        """Parse and run one delivery. A contract breach is never requeued."""
        try:
            job = ExportJob.from_bytes(body)
        except ExportJobError as exc:
            self._logger.error(
                "export.rejected",
                error_code=exc.code,
                queue=DEFAULT_QUEUE,
                redelivered=redelivered,
                **exc.details,
            )
            self.exports_failed += 1
            return ExportOutcome(failed=True, error_code=exc.code, requeue=False)
        return self.handle_job(job)

    # ------------------------------------------------------------------ the loop

    def stop(self) -> None:
        """Finish the delivery in flight and return. Never kills an export mid-render."""
        self._stop.set()

    def run(self, consumer: ConsumerPort, *, max_messages: int | None = None) -> int:
        """Serial consume loop over `export.jobs`. Returns the number of deliveries handled.

        This did not exist. The worker had `handle_message(body: bytes)` and nothing that read a
        broker, so "the export consumer" was a function no entry point could drive — the module
        docstring called it the consumer, and it could not consume.

        The classification is `AgentRunWorker.run`'s, deliberately identical: requeue a transient
        failure, dead-letter a verdict or a contract breach, ack a decided outcome. The two queues
        have the same durability contract, and two different answers to "is this worth retrying"
        would be a bug waiting in whichever one was wrong.

        Serial, and prefetch is the caller's to pin at 1: an export holds a whole rendered
        document in memory, and this worker shares 4 vCPU with the API and the OCR worker.
        """
        handled = 0
        while not self._stop.is_set():
            if max_messages is not None and handled >= max_messages:
                break
            message = consumer.next_message(timeout_seconds=self._poll_timeout_seconds)
            if message is None:
                if max_messages is not None:
                    break
                continue
            outcome = self.handle_message(message.body, redelivered=message.redelivered)
            handled += 1
            if outcome.requeue:
                consumer.nack(message.delivery_tag, requeue=True)
            elif outcome.failed:
                consumer.nack(message.delivery_tag, requeue=False)  # -> export.jobs.dlq
            else:
                consumer.ack(message.delivery_tag)
        return handled


__all__ = [
    "CONTRACT_VERSION",
    "DEFAULT_POLL_TIMEOUT_SECONDS",
    "DEFAULT_QUEUE",
    "FORBIDDEN_FIELDS",
    "RETRYABLE_ERROR_CODES",
    "TERMINAL_ERRORS",
    "ArtifactSinkPort",
    "ConsumerPort",
    "ExportIdentity",
    "ExportJob",
    "ExportJobError",
    "ExportJobWorker",
    "ExportLedgerPort",
    "ExportOutcome",
    "ExportResult",
    "ExportResultPort",
    "ExportResultUnavailable",
    "ExportSettings",
    "ExportSinkUnavailable",
    "ExportSourcePort",
    "QueueMessage",
    "renderer_for",
]

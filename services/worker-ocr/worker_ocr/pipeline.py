"""The stage sequencer. The order is the contract, not an implementation detail:

    validate → quarantine → native text layer if present, else OCR → Document IR → quality.

Nothing before the validation gate touches the document's structure, and nothing after a
quarantine or rejection runs at all: no page is rendered, no model is loaded, no text is read.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final

from docagent_shared.evidence import Sensitivity
from docagent_shared.ids import DocumentId, TenantId, VersionId
from docagent_shared.ports import ClockPort, LoggerPort
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import (
    DurationBudgetExceededError,
    OcrWorkerError,
    PageBudgetExceededError,
)
from .ir import (
    DocumentIR,
    OcrStatus,
    PageDraft,
    SourceRef,
    build_document_ir,
)
from .jobs import OcrJob, OcrProfile
from .logs import NullLogger
from .native import (
    ExtractionPlan,
    NativeTextPort,
    PageRoute,
    missing_layer_draft,
    plan_extraction,
)
from .ocr import OcrEnginePort, PageRendererPort, failed_page_result
from .ports import ObjectStorePort
from .review import ReviewThresholds, make_assessor, review_summary
from .validation import (
    AntivirusPort,
    Decision,
    ValidationLimits,
    ValidationVerdict,
    check_size,
    scan_or_quarantine,
    validate_source,
)


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(tz=UTC)


@dataclass(frozen=True, slots=True)
class PipelineDeps:
    """Injected collaborators. Factories receive the bytes already in tmpfs, so neither the
    native reader nor the renderer ever reaches back to storage or to the network."""

    storage: ObjectStorePort
    antivirus: AntivirusPort | None
    native_source: Callable[[bytes, OcrJob], NativeTextPort | None]
    renderer: Callable[[bytes, OcrJob], PageRendererPort | None] = lambda data, job: None
    ocr_engine: OcrEnginePort | None = None
    clock: ClockPort = field(default_factory=SystemClock)
    logger: LoggerPort = field(default_factory=NullLogger)
    monotonic: Callable[[], float] = time.monotonic


class PipelineMetrics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pages_total: int = Field(default=0, ge=0)
    pages_native: int = Field(default=0, ge=0)
    pages_ocr: int = Field(default=0, ge=0)
    pages_failed: int = Field(default=0, ge=0)
    pages_needing_review: int = Field(default=0, ge=0)
    size_bytes: int = Field(default=0, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    stage_durations: Mapping[str, int] = Field(default_factory=dict)

    def log_fields(self) -> dict[str, object]:
        return {
            "page_count": self.pages_total,
            "pages_native": self.pages_native,
            "pages_ocr": self.pages_ocr,
            "pages_failed": self.pages_failed,
            "pages_needing_review": self.pages_needing_review,
            "size_bytes": self.size_bytes,
            "duration_ms": self.duration_ms,
            "stage_durations": dict(self.stage_durations),
        }


# `OcrStatus` -> the vocabulary `PATCH /internal/v1/documents/{id}/versions/{vid}/ocr` accepts.
# Deliberately explicit: the overlap is partial and `ready` != `succeeded`, which is what made
# every successful extraction's callback a 422. `QUARANTINED` is absent on purpose -- see
# `PipelineResult.wire_status` for why neither available value would be honest.
_CALLBACK_STATUS: Final[Mapping[OcrStatus, str]] = {
    OcrStatus.READY: "succeeded",
    OcrStatus.NEEDS_REVIEW: "needs_review",
    OcrStatus.REJECTED: "rejected",
    OcrStatus.FAILED: "failed",
}


class PipelineResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    status: OcrStatus
    verdict: ValidationVerdict | None = None
    ir: DocumentIR | None = Field(default=None, repr=False)
    ir_object_ref: str | None = None
    # The digest of the IR bytes *as stored*, reported by whoever wrote them. `document_versions`
    # cannot reach `ready` without it -- `document_versions_ready_needs_ir` requires `ir_sha256`
    # next to `ir_storage_key` -- and no party downstream of the write can produce it honestly.
    # None means no IR was written. It never means "unknown, assume intact".
    ir_sha256: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    metrics: PipelineMetrics = PipelineMetrics()
    error_code: str | None = None

    @model_validator(mode="after")
    def _ir_reference_is_whole(self) -> PipelineResult:
        """A stored IR is a ref AND a digest, or it is not a stored IR.

        Reporting one without the other is what produced the dead end this field exists to clear:
        the API got a reference it could record and no hash the CHECK would accept, so a
        successful extraction could never mark its own version ready. Pairing them here means a
        half-reference cannot be constructed at all, rather than being caught three services away.
        """
        if (self.ir_object_ref is None) != (self.ir_sha256 is None):
            raise ValueError("ir_reference_requires_both_ref_and_digest")
        return self

    @property
    def processed(self) -> bool:
        return self.ir is not None

    @property
    def wire_status(self) -> str | None:
        """This result's status in the callback's vocabulary, or None if it has no representation.

        The two vocabularies are not the same and were assumed to be: `OcrStatus.READY` is
        "ready" and the route's `OcrResult.status` wants "succeeded", so every successful
        extraction was refused with a 422.

        `QUARANTINED` returns None, and that is a reported gap rather than a mapping. The route's
        vocabulary cannot express quarantine at all, and neither available answer is honest:
        `rejected` would assert a verdict on a document that may only have failed to be scanned
        (scanner unavailable is a quarantine, not a rejection), and `succeeded` would be far
        worse -- `_document_state`'s fallback branch returns `READY`, so a mapped-through
        quarantine could mark an unscanned document ready. The worker declines to send instead.
        """
        return _CALLBACK_STATUS.get(self.status)

    def callback_payload(self) -> dict[str, object]:
        """What the API callback receives: status, refs and counts. Never text.

        `status` is projected onto the route's vocabulary; see `wire_status`. A status with no
        representation is omitted rather than guessed, and `OcrWorker` refuses to send the report.
        """
        payload: dict[str, object] = {
            "error_code": self.error_code,
            "ir_object_ref": self.ir_object_ref,
            **self.metrics.log_fields(),
        }
        if self.wire_status is not None:
            payload["status"] = self.wire_status
        if self.verdict is not None:
            payload["validation"] = self.verdict.log_fields()
        if self.ir is not None:
            payload["pages_needing_review_list"] = list(self.ir.pages_needing_review)
            payload["ir_version"] = self.ir.ir_version
            payload["source_hash"] = self.ir.source_hash
        # Omitted rather than sent as null when absent: an absent key is the honest shape for
        # "no IR was written", and it keeps the no-IR payload byte-identical to the old contract.
        if self.ir_sha256 is not None:
            payload["ir_sha256"] = self.ir_sha256
        return payload

    def log_fields(self) -> dict[str, object]:
        return {
            "status": self.status.value,
            "error_code": self.error_code,
            **self.metrics.log_fields(),
        }


def ir_object_ref(document_id: str, version_id: str) -> str:
    return f"ir/{document_id}/{version_id}.json"


def run_pipeline(
    job: OcrJob,
    deps: PipelineDeps,
    *,
    limits: ValidationLimits | None = None,
    thresholds: ReviewThresholds | None = None,
    on_page: Callable[[int, int], None] | None = None,
) -> PipelineResult:
    """Run one document end to end. Returns a result; never raises on untrusted input."""
    # The job may only tighten the operator's caps. A message on the bus widening a limit is
    # exactly the escalation path this worker must not have.
    effective = (limits or ValidationLimits()).narrowed(
        max_pages=job.max_pages, max_duration_seconds=job.max_duration_seconds
    )
    log = deps.logger
    ids = job.log_fields()
    started = deps.monotonic()
    stages: dict[str, int] = {}

    def elapsed_ms(since: float) -> int:
        return int((deps.monotonic() - since) * 1000)

    def finish(
        status: OcrStatus,
        *,
        verdict: ValidationVerdict | None = None,
        ir: DocumentIR | None = None,
        ir_ref: str | None = None,
        ir_sha256: str | None = None,
        error_code: str | None = None,
        metrics: PipelineMetrics | None = None,
    ) -> PipelineResult:
        resolved = metrics or PipelineMetrics(
            size_bytes=verdict.size_bytes if verdict else 0,
            duration_ms=elapsed_ms(started),
            stage_durations=dict(stages),
        )
        result = PipelineResult(
            status=status,
            verdict=verdict,
            ir=ir,
            ir_object_ref=ir_ref,
            ir_sha256=ir_sha256,
            metrics=resolved,
            error_code=error_code,
        )
        event = {
            OcrStatus.READY: "ocr.completed",
            OcrStatus.NEEDS_REVIEW: "ocr.needs_review",
            OcrStatus.QUARANTINED: "ocr.quarantined",
            OcrStatus.REJECTED: "ocr.rejected",
            OcrStatus.FAILED: "ocr.failed",
        }[status]
        emit = log.error if status is OcrStatus.FAILED else log.info
        emit(event, **ids, **result.log_fields())
        return result

    log.info("ocr.started", **ids, stage="head")

    # ---- stage 1: object head, before a single byte is downloaded
    stage_started = deps.monotonic()
    head = deps.storage.head(job.object_ref, tenant_id=TenantId(job.identity.tenant_id))
    stages["head"] = elapsed_ms(stage_started)
    size_reason = check_size(head.size_bytes, effective)
    if size_reason is not None:
        verdict = ValidationVerdict(
            decision=Decision.REJECT,
            reason_code=size_reason,
            size_bytes=head.size_bytes,
            sensitivity=Sensitivity.resolve(head.sensitivity),
        )
        return finish(OcrStatus.REJECTED, verdict=verdict, error_code=size_reason.value)

    # ---- stage 2: fetch into the worker's own tmpfs
    stage_started = deps.monotonic()
    data = deps.storage.fetch(
        job.object_ref, tenant_id=TenantId(job.identity.tenant_id), max_bytes=effective.max_bytes
    )
    stages["fetch"] = elapsed_ms(stage_started)

    # ---- stage 3: antivirus, then validation. No verdict, no processing.
    stage_started = deps.monotonic()
    scan = scan_or_quarantine(
        deps.antivirus,
        data,
        tenant_id=TenantId(job.identity.tenant_id),
        correlation_id=job.identity.correlation_id,
    )
    stages["scan"] = elapsed_ms(stage_started)

    stage_started = deps.monotonic()
    verdict = validate_source(
        data,
        scan=scan,
        limits=effective,
        declared_media_type=head.declared_media_type,
        declared_extension=head.declared_extension,
        sensitivity=head.sensitivity,
    )
    stages["validate"] = elapsed_ms(stage_started)
    log.info("ocr.validated", **ids, **verdict.log_fields())
    if not verdict.accepted:
        status = (
            OcrStatus.QUARANTINED if verdict.decision is Decision.QUARANTINE else OcrStatus.REJECTED
        )
        return finish(status, verdict=verdict, error_code=verdict.reason_code.value)

    # ---- stage 4: routing. Native text layer first, OCR only where it is missing or broken.
    source = deps.native_source(data, job)
    if source is None:
        return finish(OcrStatus.FAILED, verdict=verdict, error_code="source_unreadable")
    stage_started = deps.monotonic()
    try:
        plan = plan_extraction(source, profile=job.ocr_profile, max_pages=effective.max_pages)
    except PageBudgetExceededError as exc:
        log.warn("ocr.page_budget_exceeded", **ids, **exc.details)
        return finish(OcrStatus.FAILED, verdict=verdict, error_code=PageBudgetExceededError.code)
    stages["plan"] = elapsed_ms(stage_started)
    log.info("ocr.planned", **ids, **plan.log_fields())
    if plan.page_count == 0:
        return finish(OcrStatus.FAILED, verdict=verdict, error_code="empty_document")

    # ---- stage 5: per-page extraction under the duration cap
    stage_started = deps.monotonic()
    renderer = deps.renderer(data, job) if plan.pages_for_ocr else None
    drafts = []
    try:
        for page_number in range(1, plan.page_count + 1):
            if deps.monotonic() - started > effective.max_duration_seconds:
                raise DurationBudgetExceededError(
                    "per-file duration cap reached",
                    page=page_number,
                    page_count=plan.page_count,
                    max_duration_seconds=effective.max_duration_seconds,
                )
            drafts.append(
                _extract_page(
                    page_number,
                    plan=plan,
                    renderer=renderer,
                    engine=deps.ocr_engine,
                    job=job,
                )
            )
            if on_page is not None:
                on_page(page_number, plan.page_count)
    except DurationBudgetExceededError as exc:
        log.warn("ocr.duration_budget_exceeded", **ids, **exc.details)
        return finish(
            OcrStatus.FAILED, verdict=verdict, error_code=DurationBudgetExceededError.code
        )
    finally:
        # Temporary files are destroyed at the end of a job, including on every failure path:
        # the scratch tmpfs is small, and a page render that outlives its job is both a capacity
        # leak and document content left on disk. The hook is optional so a renderer holding
        # nothing — every test fake included — needs no teardown.
        _release(renderer)
    stages["extract"] = elapsed_ms(stage_started)

    # ---- stage 6: Document IR, with a review decision for every page
    stage_started = deps.monotonic()
    assessor = make_assessor(thresholds)
    reviews = [assessor(draft) for draft in drafts]
    document_ir = build_document_ir(
        tenant_id=TenantId(job.identity.tenant_id),
        document_id=DocumentId(job.document_id),
        version_id=VersionId(job.version_id),
        source_hash=verdict.checksum or "",
        sensitivity=verdict.sensitivity,
        source_ref=SourceRef(
            object_ref=job.object_ref,
            checksum=verdict.checksum or "",
            size_bytes=verdict.size_bytes,
            media_type=verdict.media_type.value if verdict.media_type else None,
        ),
        pages=drafts,
        assess=assessor,
        created_at=deps.clock.now(),
    )
    stages["build_ir"] = elapsed_ms(stage_started)

    stage_started = deps.monotonic()
    ref = ir_object_ref(job.document_id, job.version_id)
    stored = deps.storage.put_json(
        ref, document_ir.model_dump(mode="json"), tenant_id=TenantId(job.identity.tenant_id)
    )
    stages["write_ir"] = elapsed_ms(stage_started)

    metrics = PipelineMetrics(
        pages_total=plan.page_count,
        pages_native=len(plan.pages_native),
        pages_ocr=len(plan.pages_for_ocr),
        pages_failed=sum(1 for draft in drafts if draft.failed),
        pages_needing_review=len(document_ir.pages_needing_review),
        size_bytes=verdict.size_bytes,
        duration_ms=elapsed_ms(started),
        stage_durations=dict(stages),
    )
    log.info("ocr.quality", **ids, **review_summary(reviews))
    return finish(
        document_ir.status,
        verdict=verdict,
        ir=document_ir,
        # The ref the store reports, not the one requested: the adapter owns the tenant prefix and
        # is the only party that knows what key it actually wrote.
        ir_ref=stored.object_ref,
        ir_sha256=stored.sha256,
        metrics=metrics,
    )


def _release(renderer: PageRendererPort | None) -> None:
    """Close a renderer that owns scratch files. Never raises: teardown must always complete."""
    close = getattr(renderer, "close", None)
    if not callable(close):
        return
    try:
        close()
    except Exception:  # noqa: BLE001 - a full or read-only tmpfs must not turn a finished job
        # into a failed one. The container's tmpfs dies with it in the worst case.
        return


def _extract_page(
    page_number: int,
    *,
    plan: ExtractionPlan,
    renderer: PageRendererPort | None,
    engine: OcrEnginePort | None,
    job: OcrJob,
) -> PageDraft:
    """One page, by its planned route. A page that cannot be read fails loudly: zero blocks and
    an error code, never an empty string presented as the page's text."""
    if plan.routes.get(page_number) is PageRoute.NATIVE:
        native = plan.native_pages.get(page_number)
        if native is None:
            return missing_layer_draft(
                page_number,
                error_code=(
                    "native_only_without_text_layer"
                    if job.ocr_profile is OcrProfile.NATIVE_ONLY
                    else "missing_text_layer"
                ),
            )
        return native.to_page_draft()

    if engine is None or renderer is None:
        return failed_page_result(
            page_number, engine_id="none", error_code="ocr_engine_unavailable"
        ).to_page_draft()
    try:
        page_ref = renderer.render(page_number)
        result = engine.recognise(page_ref, languages=job.languages)
    except OcrWorkerError as exc:
        # A typed failure keeps its own stable code, because the remedies differ and the
        # operator reads this code: `ocr_language_unavailable` means "add a language pack",
        # `ocr_engine_unavailable` means "the engine or its binary is missing". Only
        # `exc.code` — a class constant — crosses the boundary; the message and details do not.
        return failed_page_result(
            page_number, engine_id="unknown", error_code=exc.code
        ).to_page_draft()
    except Exception:  # noqa: BLE001 - any other engine/renderer failure becomes a failed page.
        # The exception text may quote a path or a fragment of the page; only the code crosses.
        return failed_page_result(
            page_number, engine_id="unknown", error_code="ocr_page_failed"
        ).to_page_draft()
    return result.to_page_draft()


__all__ = [
    "PipelineDeps",
    "PipelineMetrics",
    "PipelineResult",
    "SystemClock",
    "ir_object_ref",
    "run_pipeline",
]

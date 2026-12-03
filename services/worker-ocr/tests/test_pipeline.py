"""The fixed order: validate -> quarantine -> native -> OCR -> IR -> quality."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

import pytest
from docagent_shared.evidence import Sensitivity
from pydantic import ValidationError

from conftest import (
    ARABIC_TEXT,
    PNG_BYTES,
    ZIP_BYTES,
    FakeAntivirus,
    FakeMonotonic,
    FakeNativeSource,
    FakeObjectStore,
    FakeOcrEngine,
    FakeRenderer,
    build_block,
    build_deps,
    build_job,
    build_native_page,
    clean_verdict,
    fake_store,
    make_pdf,
)
from worker_ocr.ir import OcrStatus, PageStatus, ReviewReason, TextSource
from worker_ocr.jobs import OcrJob, OcrProfile
from worker_ocr.native import NativeTextPort
from worker_ocr.ocr import OcrPageResult
from worker_ocr.pipeline import PipelineDeps, PipelineResult, ir_object_ref, run_pipeline
from worker_ocr.ports import ObjectHead
from worker_ocr.validation import ReasonCode, ScanState, ValidationLimits


class RecordingFactory:
    """Records whether the pipeline ever built a native reader or a renderer."""

    def __init__(self, value: NativeTextPort | None = None) -> None:
        self.value = value
        self.calls = 0

    def __call__(self, data: bytes, job: OcrJob) -> NativeTextPort | None:
        self.calls += 1
        return self.value


# ------------------------------------------------------------------ the quarantine gate


def test_no_antivirus_verdict_quarantines_and_nothing_else_runs() -> None:
    native = RecordingFactory(FakeNativeSource([build_native_page()]))
    engine = FakeOcrEngine()
    deps = build_deps(antivirus=FakeAntivirus(None), native_source=native, ocr_engine=engine)
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.QUARANTINED
    assert result.error_code == ReasonCode.ANTIVIRUS_VERDICT_MISSING.value
    assert native.calls == 0  # the text layer was never read
    assert engine.calls == []  # the model was never asked
    assert result.ir is None
    assert fake_store(deps).puts == []


def test_a_scanner_that_raises_quarantines_too() -> None:
    deps = build_deps(antivirus=FakeAntivirus(raises=True))
    assert run_pipeline(build_job(), deps).status is OcrStatus.QUARANTINED


def test_an_infected_document_quarantines() -> None:
    deps = build_deps(antivirus=FakeAntivirus(clean_verdict(state=ScanState.INFECTED)))
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.QUARANTINED
    assert result.error_code == ReasonCode.ANTIVIRUS_INFECTED.value


def test_a_spoofed_type_is_rejected_before_extraction() -> None:
    native = RecordingFactory()
    deps = build_deps(data=ZIP_BYTES, native_source=native)
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.REJECTED
    assert native.calls == 0


def test_an_oversize_object_is_refused_without_being_downloaded() -> None:
    storage = FakeObjectStore(
        make_pdf(1),
        head=ObjectHead(object_ref="k", size_bytes=10**9, declared_media_type="application/pdf"),
    )
    deps = build_deps(storage=storage)
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.REJECTED
    assert result.error_code == ReasonCode.SIZE_CAP_EXCEEDED.value
    assert storage.fetches == []


def test_an_encrypted_pdf_is_rejected() -> None:
    deps = build_deps(data=make_pdf(1, encrypted=True))
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.REJECTED
    assert result.error_code == ReasonCode.ENCRYPTED_DOCUMENT.value


def test_an_absent_sensitivity_is_treated_as_sensitive_in_the_ir() -> None:
    storage = FakeObjectStore(
        make_pdf(1),
        head=ObjectHead(
            object_ref="k",
            size_bytes=len(make_pdf(1)),
            declared_media_type="application/pdf",
            declared_extension="pdf",
        ),
    )
    result = run_pipeline(build_job(), build_deps(storage=storage))
    assert result.ir is not None
    assert result.ir.sensitivity is Sensitivity.SENSITIVE


# ------------------------------------------------------------------ native before OCR


def test_a_page_with_a_text_layer_never_reaches_the_model() -> None:
    engine = FakeOcrEngine()
    deps = build_deps(native_pages=[build_native_page()], ocr_engine=engine)
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.READY
    assert engine.calls == []
    assert result.metrics.pages_native == 1
    assert result.metrics.pages_ocr == 0
    assert result.ir is not None
    assert result.ir.pages[0].source is TextSource.NATIVE_TEXT_LAYER


def test_only_the_scanned_pages_are_sent_to_the_model() -> None:
    engine = FakeOcrEngine()
    renderer = FakeRenderer()
    deps = build_deps(
        data=make_pdf(3),
        native_pages=[build_native_page(page_number=1), None, build_native_page(page_number=3)],
        ocr_engine=engine,
        renderer=lambda data, job: renderer,
    )
    result = run_pipeline(build_job(), deps)
    assert engine.calls == [2]
    assert renderer.rendered == [2]
    assert result.metrics.pages_native == 2
    assert result.metrics.pages_ocr == 1
    assert result.ir is not None
    assert [page.source for page in result.ir.pages] == [
        TextSource.NATIVE_TEXT_LAYER,
        TextSource.OCR,
        TextSource.NATIVE_TEXT_LAYER,
    ]


def test_force_ocr_sends_every_page_to_the_model() -> None:
    engine = FakeOcrEngine()
    deps = build_deps(
        data=make_pdf(2),
        native_pages=[build_native_page(page_number=1), build_native_page(page_number=2)],
        ocr_engine=engine,
    )
    result = run_pipeline(build_job(ocr_profile=OcrProfile.FORCE_OCR), deps)
    assert engine.calls == [1, 2]
    assert result.metrics.pages_ocr == 2


def test_native_only_never_calls_the_model_and_flags_the_missing_page() -> None:
    engine = FakeOcrEngine()
    deps = build_deps(
        data=make_pdf(2),
        native_pages=[build_native_page(page_number=1), None],
        ocr_engine=engine,
    )
    result = run_pipeline(build_job(ocr_profile=OcrProfile.NATIVE_ONLY), deps)
    assert engine.calls == []
    assert result.status is OcrStatus.NEEDS_REVIEW
    assert result.ir is not None
    assert result.ir.pages[1].status is PageStatus.FAILED
    assert result.ir is not None
    assert result.ir.pages[1].error_code == "native_only_without_text_layer"


def test_the_language_hints_from_the_job_reach_the_engine() -> None:
    engine = FakeOcrEngine()
    deps = build_deps(native_pages=[None], ocr_engine=engine)
    run_pipeline(build_job(languages=("ar", "fr")), deps)
    assert engine.languages == [("ar", "fr")]


# ---------------------------------------------------------------- failures and honesty


def test_a_missing_engine_fails_the_page_instead_of_returning_empty_text() -> None:
    deps = build_deps(native_pages=[None], ocr_engine=None)
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.FAILED
    assert result.ir is None or result.ir.pages[0].error_code == "ocr_engine_unavailable"


def test_an_engine_that_raises_fails_only_its_page() -> None:
    deps = build_deps(
        data=make_pdf(2),
        native_pages=[build_native_page(page_number=1), None],
        ocr_engine=FakeOcrEngine(raises=True),
    )
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.NEEDS_REVIEW
    assert result.ir is not None
    assert result.ir.pages[0].status is PageStatus.EXTRACTED
    assert result.ir is not None
    assert result.ir.pages[1].status is PageStatus.FAILED
    assert result.ir is not None
    assert result.ir.pages[1].error_code == "ocr_page_failed"
    assert result.metrics.pages_failed == 1


def test_a_low_confidence_page_is_marked_needs_review_not_ready() -> None:
    deps = build_deps(native_pages=[None], ocr_engine=FakeOcrEngine(default_confidence=0.41))
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.NEEDS_REVIEW
    assert result.ir is not None
    assert ReviewReason.LOW_PAGE_CONFIDENCE in result.ir.pages[0].review_reasons
    # The text is kept: a reviewer needs something to correct.
    assert result.ir is not None
    assert result.ir.pages[0].blocks


def test_a_document_whose_every_page_fails_is_failed() -> None:
    deps = build_deps(
        data=make_pdf(2),
        native_pages=[None, None],
        ocr_engine=FakeOcrEngine(raises=True),
    )
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.FAILED
    assert result.metrics.pages_failed == 2


def test_an_unreadable_source_fails_the_job() -> None:
    deps = build_deps(native_source=RecordingFactory(None))
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.FAILED
    assert result.error_code == "source_unreadable"


def test_an_empty_document_fails() -> None:
    deps = build_deps(native_source=RecordingFactory(FakeNativeSource([])))
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.FAILED
    assert result.error_code == "empty_document"


# --------------------------------------------------------------------------- the caps


def test_an_overlong_document_is_rejected_on_the_pre_flight_estimate() -> None:
    deps = build_deps(data=make_pdf(6))
    result = run_pipeline(build_job(), deps, limits=ValidationLimits(max_pages=3))
    assert result.status is OcrStatus.REJECTED
    assert result.error_code == ReasonCode.PAGE_CAP_EXCEEDED.value
    assert fake_store(deps).puts == []


def opaque_deps(pages: int, **overrides: object) -> PipelineDeps:
    """A PDF whose page count the cheap pre-flight cannot see (compressed xref), so the cap has
    to hold at extraction time."""
    data = b"%PDF-1.7\nobject streams only, no plain page markers\nstartxref\n0\n%%EOF\n"
    return build_deps(
        data=data,
        native_pages=[build_native_page(page_number=n + 1) for n in range(pages)],
        **overrides,
    )


def test_the_page_cap_fails_the_job_instead_of_truncating_the_document() -> None:
    deps = opaque_deps(6)
    result = run_pipeline(build_job(), deps, limits=ValidationLimits(max_pages=3))
    assert result.status is OcrStatus.FAILED
    assert result.error_code == "page_budget_exceeded"
    assert result.ir is None
    assert fake_store(deps).puts == []  # no partial IR is ever written


def test_a_job_cannot_widen_the_operator_page_cap() -> None:
    deps = opaque_deps(6)
    result = run_pipeline(build_job(max_pages=1000), deps, limits=ValidationLimits(max_pages=3))
    assert result.error_code == "page_budget_exceeded"


def test_a_job_may_lower_the_page_cap() -> None:
    deps = opaque_deps(6)
    result = run_pipeline(build_job(max_pages=2), deps, limits=ValidationLimits(max_pages=300))
    assert result.error_code == "page_budget_exceeded"


def test_the_duration_cap_stops_a_slow_document() -> None:
    pages = [build_native_page(page_number=n + 1) for n in range(4)]
    deps = build_deps(data=make_pdf(4), native_pages=pages, monotonic=FakeMonotonic(step=100.0))
    result = run_pipeline(build_job(), deps, limits=ValidationLimits(max_duration_seconds=60))
    assert result.status is OcrStatus.FAILED
    assert result.error_code == "duration_budget_exceeded"
    assert result.ir is None


def test_a_job_cannot_widen_the_operator_duration_cap() -> None:
    pages = [build_native_page(page_number=n + 1) for n in range(4)]
    deps = build_deps(data=make_pdf(4), native_pages=pages, monotonic=FakeMonotonic(step=100.0))
    result = run_pipeline(
        build_job(max_duration_seconds=100000),
        deps,
        limits=ValidationLimits(max_duration_seconds=60),
    )
    assert result.error_code == "duration_budget_exceeded"


# -------------------------------------------------------------------- IR and reporting


def test_the_ir_is_written_once_under_a_deterministic_key() -> None:
    deps = build_deps()
    result = run_pipeline(build_job(), deps)
    assert len(fake_store(deps).puts) == 1
    key, payload = fake_store(deps).puts[0]
    assert key == ir_object_ref("doc-1", "ver-1") == "ir/doc-1/ver-1.json"
    assert result.ir_object_ref == key
    assert payload["ir_version"] == "1.0"


def test_the_ir_digest_covers_the_bytes_that_were_stored() -> None:
    """The pipeline reports the writer's digest, never one it recomputed from its own object.

    Recomputing here would hash a *reconstruction* of the IR and attest to that instead of to the
    stored bytes, which is the difference between an integrity claim and a guess.
    """
    deps = build_deps()
    result = run_pipeline(build_job(), deps)
    _key, payload = fake_store(deps).puts[0]

    body = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    assert result.ir_sha256 == f"sha256:{hashlib.sha256(body).hexdigest()}"
    assert result.callback_payload()["ir_sha256"] == result.ir_sha256


def test_a_result_cannot_carry_an_ir_reference_without_its_digest() -> None:
    """Half a reference is the defect this field closed; it is now unconstructable.

    `document_versions_ready_needs_ir` requires `ir_storage_key` AND `ir_sha256`, so a result
    carrying one of the two can only ever produce a version stuck short of `ready`.
    """
    for half in ({"ir_object_ref": "ir/doc-1/ver-1.json"}, {"ir_sha256": f"sha256:{'a' * 64}"}):
        with pytest.raises(ValidationError):
            PipelineResult(status=OcrStatus.READY, **half)  # type: ignore[arg-type]


def test_a_quarantined_result_has_no_wire_status_and_is_not_mapped_to_one() -> None:
    """The route's vocabulary cannot express quarantine, so the worker declines to claim one.

    `OcrResult.status` is `succeeded|failed|needs_review|rejected`. Neither available answer is
    honest for a quarantine: `rejected` asserts a verdict on a document that may only have failed
    to be *scanned*, and `succeeded` is far worse, because `_document_state`'s fallback branch
    returns READY -- so a mapped-through quarantine could mark an unscanned document ready.
    """
    deps = build_deps(antivirus=FakeAntivirus(None))
    result = run_pipeline(build_job(), deps)

    assert result.status is OcrStatus.QUARANTINED
    assert result.wire_status is None
    assert "status" not in result.callback_payload()


@pytest.mark.parametrize(
    ("status", "wire"),
    [
        (OcrStatus.READY, "succeeded"),
        (OcrStatus.NEEDS_REVIEW, "needs_review"),
        (OcrStatus.REJECTED, "rejected"),
        (OcrStatus.FAILED, "failed"),
    ],
)
def test_every_reportable_status_is_in_the_routes_own_vocabulary(
    status: OcrStatus, wire: str
) -> None:
    """`ready` -> `succeeded` is the one that mattered: it made every success a 422."""
    assert PipelineResult(status=status).wire_status == wire


def test_a_result_with_no_ir_reports_neither_a_ref_nor_a_digest() -> None:
    """A quarantined document wrote no IR, so it claims no integrity for one."""
    deps = build_deps(antivirus=FakeAntivirus(clean_verdict(state=ScanState.INFECTED)))
    result = run_pipeline(build_job(), deps)
    assert result.status is OcrStatus.QUARANTINED
    assert result.ir_object_ref is None
    assert result.ir_sha256 is None
    # Absent, not null: the API model forbids unknown fields and this keeps the no-IR payload
    # byte-identical to what it was before the digest existed.
    assert "ir_sha256" not in result.callback_payload()


def test_the_stored_ir_binds_every_block_to_the_source_hash() -> None:
    deps = build_deps(
        native_pages=[None],
        ocr_engine=FakeOcrEngine(
            results={
                1: OcrPageResult(
                    page_number=1,
                    blocks=(build_block(text=ARABIC_TEXT, confidence=0.97),),
                    confidence=0.97,
                    engine_id="fake-ocr",
                    language="ar",
                )
            }
        ),
    )
    result = run_pipeline(build_job(), deps)
    assert result.ir is not None
    block = result.ir.pages[0].blocks[0]
    assert result.verdict is not None
    assert block.provenance.content_hash == result.verdict.checksum
    assert block.text == ARABIC_TEXT  # verbatim, including diacritics and tatweel
    assert block.provenance.block_id == "p0001-b000"


def test_an_image_document_is_one_page() -> None:
    deps = build_deps(
        data=PNG_BYTES,
        storage=FakeObjectStore(
            PNG_BYTES,
            head=ObjectHead(
                object_ref="k",
                size_bytes=len(PNG_BYTES),
                declared_media_type="image/png",
                declared_extension="png",
                sensitivity="internal",
            ),
        ),
        native_pages=[None],
    )
    result = run_pipeline(build_job(), deps)
    assert result.metrics.pages_total == 1
    assert result.ir is not None
    assert result.ir.source_ref.media_type == "image/png"


def test_metrics_and_stage_durations_are_recorded() -> None:
    deps = build_deps(data=make_pdf(2), native_pages=[build_native_page(), None])
    result = run_pipeline(build_job(), deps)
    assert result.metrics.pages_total == 2
    assert result.metrics.size_bytes == len(make_pdf(2))
    assert {"head", "fetch", "scan", "validate", "plan", "extract", "build_ir", "write_ir"} <= set(
        result.metrics.stage_durations
    )


def test_the_callback_payload_is_status_refs_and_counts() -> None:
    result = run_pipeline(build_job(), build_deps())
    payload = result.callback_payload()
    # `succeeded`, NOT `OcrStatus.READY.value`. The pipeline's own vocabulary says "ready"; the
    # route's `OcrResult.status` says "succeeded", and the two were assumed identical -- which
    # made the callback of every successful extraction a 422.
    assert result.status is OcrStatus.READY
    assert payload["status"] == "succeeded"
    assert payload["ir_object_ref"] == "ir/doc-1/ver-1.json"
    validation = payload["validation"]
    assert isinstance(validation, Mapping)
    assert validation["decision"] == "accept"
    assert "pages" not in payload


def test_the_page_callback_fires_once_per_page() -> None:
    seen: list[tuple[int, int]] = []
    deps = build_deps(
        data=make_pdf(3),
        native_pages=[build_native_page(page_number=n + 1) for n in range(3)],
    )
    run_pipeline(build_job(), deps, on_page=lambda page, total: seen.append((page, total)))
    assert seen == [(1, 3), (2, 3), (3, 3)]


def test_the_pipeline_never_raises_on_untrusted_input() -> None:
    for data in (b"", ZIP_BYTES, make_pdf(1, encrypted=True), b"%PDF-" + b"\xff" * 100):
        deps = build_deps(data=data, storage=FakeObjectStore(data))
        result = run_pipeline(build_job(), deps)
        assert isinstance(result.status, OcrStatus)

"""Log hygiene: identifiers, counts, confidences and durations — nothing else, ever."""

from __future__ import annotations

import io
import json

import pytest

from conftest import (
    ARABIC_TEXT,
    CANARY,
    FRENCH_TEXT,
    FakeAntivirus,
    FakeLogger,
    FakeOcrEngine,
    build_block,
    build_deps,
    build_job,
    build_native_page,
    fake_store,
    make_pdf,
)
from worker_ocr.errors import JobContractError, PageBudgetExceededError
from worker_ocr.logs import ALLOWED_FIELDS, MAX_VALUE_CHARS, StderrJsonLogger, sanitise
from worker_ocr.ocr import OcrPageResult
from worker_ocr.pipeline import PipelineDeps, run_pipeline

# ------------------------------------------------------------------- the allowlist


def test_an_unknown_field_is_dropped_and_only_its_name_reported() -> None:
    out = sanitise({"tenant_id": "tenant-a", "excerpt": CANARY})
    assert out == {"tenant_id": "tenant-a", "dropped_fields": ["excerpt"]}


@pytest.mark.parametrize(
    "key", ["text", "content", "excerpt", "prompt", "filename", "email", "user_id", "object_ref"]
)
def test_the_fields_that_must_never_be_logged_are_not_allowlisted(key: str) -> None:
    assert key not in ALLOWED_FIELDS
    assert sanitise({key: CANARY})["dropped_fields"] == [key]


def test_a_long_value_is_dropped_even_under_an_allowlisted_key() -> None:
    out = sanitise({"reason_code": "x" * (MAX_VALUE_CHARS + 1)})
    assert "reason_code" not in out
    assert out["dropped_fields"] == ["reason_code"]


def test_a_multiline_value_is_dropped() -> None:
    out = sanitise({"error_code": "boom\nTraceback: /quarantine/contrat.pdf"})
    assert "error_code" not in out


def test_counts_confidences_and_none_survive() -> None:
    out = sanitise({"page_count": 12, "confidence": 0.92, "needs_review": True, "error_code": None})
    assert out == {
        "page_count": 12,
        "confidence": 0.92,
        "needs_review": True,
        "error_code": None,
    }


def test_nested_structures_are_filtered_too() -> None:
    out = sanitise({"stage_durations": {"extract": 120, "note": CANARY}})
    assert out["stage_durations"]["extract"] == 120
    assert "note" not in out["stage_durations"]


def test_an_object_that_is_not_a_scalar_is_dropped() -> None:
    assert sanitise({"page": object()})["dropped_fields"] == ["page"]


# ------------------------------------------------------------------ the emitted line


def emit(**fields: object) -> dict[str, object]:
    stream = io.StringIO()
    StderrJsonLogger(stream=stream).info("ocr.completed", **fields)
    line: dict[str, object] = json.loads(stream.getvalue())
    return line


def test_an_emitted_line_is_json_with_level_service_and_event() -> None:
    line = emit(tenant_id="tenant-a", page_count=3)
    assert line["level"] == "info"
    assert line["service"] == "worker-ocr"
    assert line["event"] == "ocr.completed"
    assert line["page_count"] == 3


@pytest.mark.parametrize("text", [FRENCH_TEXT, ARABIC_TEXT, CANARY])
def test_document_text_cannot_be_emitted(text: str) -> None:
    line = emit(tenant_id="tenant-a", text=text, excerpt=text, confidence=0.9)
    rendered = json.dumps(line, ensure_ascii=False)
    assert text not in rendered
    assert line["dropped_fields"] == ["excerpt", "text"]


def test_an_event_name_built_from_content_is_replaced() -> None:
    stream = io.StringIO()
    StderrJsonLogger(stream=stream).warn(f"ocr failed on {CANARY}")
    line = json.loads(stream.getvalue())
    assert line["event"] == "event_name_invalid"
    assert CANARY not in stream.getvalue()


def test_every_level_is_filtered_identically() -> None:
    stream = io.StringIO()
    logger = StderrJsonLogger(stream=stream)
    logger.info("ocr.started", excerpt=CANARY)
    logger.warn("ocr.needs_review", excerpt=CANARY)
    logger.error("ocr.failed", excerpt=CANARY)
    assert CANARY not in stream.getvalue()
    assert stream.getvalue().count("dropped_fields") == 3


# --------------------------------------------------------------- the pipeline's own logs


def canary_deps(**overrides: object) -> PipelineDeps:
    """A document whose every block is the canary, so a leak anywhere is detectable."""
    return build_deps(
        native_pages=[None],
        ocr_engine=FakeOcrEngine(
            results={
                1: OcrPageResult(
                    page_number=1,
                    blocks=(build_block(text=CANARY, confidence=0.4),),
                    confidence=0.4,
                    engine_id="fake-ocr",
                    language="fr",
                )
            }
        ),
        **overrides,
    )


def test_a_full_run_never_passes_document_text_to_the_logger() -> None:
    logger = FakeLogger()
    deps = canary_deps(logger=logger)
    result = run_pipeline(build_job(), deps)
    # The canary really was in the document: the IR written to storage contains it.
    assert CANARY in json.dumps(fake_store(deps).puts[0][1], ensure_ascii=False)
    assert result.ir is not None
    assert result.ir.pages[0].blocks[0].text == CANARY
    # ...and nowhere in anything handed to a logger.
    assert logger.leaks(CANARY) == []
    assert logger.records  # the run was logged at all


def test_a_full_run_logs_no_filename_and_no_object_ref() -> None:
    logger = FakeLogger()
    job = build_job(object_ref="quarantine/tenant-a/contrat-dupont-2026.pdf")
    deps = build_deps(logger=logger)
    run_pipeline(job, deps)
    assert logger.leaks("contrat-dupont") == []


def test_the_logged_events_cover_the_stages() -> None:
    logger = FakeLogger()
    run_pipeline(build_job(), build_deps(logger=logger))
    assert {"ocr.started", "ocr.validated", "ocr.planned", "ocr.quality", "ocr.completed"} <= set(
        logger.events()
    )


def test_a_quarantine_is_logged_with_a_code_and_no_content() -> None:
    logger = FakeLogger()
    deps = canary_deps(logger=logger, antivirus=FakeAntivirus(None))
    run_pipeline(build_job(), deps)
    assert "ocr.quarantined" in logger.events()
    assert logger.leaks(CANARY) == []


def test_every_pipeline_log_field_is_allowlisted() -> None:
    logger = FakeLogger()
    deps = build_deps(
        data=make_pdf(2),
        native_pages=[build_native_page(), None],
        logger=logger,
    )
    run_pipeline(build_job(), deps)
    unknown = {
        key for record in logger.records for key in record.fields if key not in ALLOWED_FIELDS
    }
    assert unknown == set()


def test_the_stderr_logger_survives_a_full_run_without_leaking() -> None:
    stream = io.StringIO()
    deps = canary_deps(logger=StderrJsonLogger(stream=stream))
    run_pipeline(build_job(), deps)
    assert CANARY not in stream.getvalue()
    assert "dropped_fields" not in stream.getvalue()  # nothing even had to be dropped


# -------------------------------------------------------------------- error envelopes


def test_an_error_envelope_carries_codes_only() -> None:
    envelope = PageBudgetExceededError(
        "document exceeds the per-file page cap", page_count=900, max_pages=300
    ).as_envelope("corr-0000001")
    assert envelope["code"] == "page_budget_exceeded"
    assert envelope["details"] == {"page_count": 900, "max_pages": 300}


def test_a_contract_error_envelope_names_fields_without_values() -> None:
    envelope = JobContractError(
        "queue message carries forbidden content fields",
        location="root",
        forbidden_fields=["ocr_text"],
    ).as_envelope("corr-0000001")
    assert CANARY not in json.dumps(envelope)
    assert envelope["details"]["forbidden_fields"] == ["ocr_text"]


def test_a_storage_object_head_log_omits_every_name() -> None:
    from worker_ocr.ports import ObjectHead

    head = ObjectHead(object_ref="quarantine/tenant-a/contrat.pdf", size_bytes=2048)
    assert head.log_fields() == {"size_bytes": 2048, "media_type": None}

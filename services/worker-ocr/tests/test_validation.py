"""Validation caps and the fail-closed antivirus gate."""

from __future__ import annotations

import pytest
from docagent_shared.evidence import Sensitivity
from docagent_shared.ids import CorrelationId, TenantId

from conftest import (
    JPEG_BYTES,
    PNG_BYTES,
    TIFF_BYTES,
    ZIP_BYTES,
    clean_verdict,
    make_pdf,
)
from worker_ocr.validation import (
    Decision,
    MediaType,
    ReasonCode,
    ScanState,
    ScanVerdict,
    ValidationLimits,
    ValidationVerdict,
    check_size,
    estimate_pdf_pages,
    extension_agrees,
    looks_encrypted_pdf,
    scan_or_quarantine,
    sha256_checksum,
    sniff_media_type,
    validate_source,
)

LIMITS = ValidationLimits(max_bytes=4096, max_pages=10)


def accept(
    data: bytes,
    *,
    declared_media_type: str | None = None,
    declared_extension: str | None = None,
    sensitivity: object = None,
) -> ValidationVerdict:
    return validate_source(
        data,
        scan=clean_verdict(),
        limits=LIMITS,
        declared_media_type=declared_media_type,
        declared_extension=declared_extension,
        sensitivity=sensitivity,
    )


# ------------------------------------------------------------------ magic-byte sniffing


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (make_pdf(1), MediaType.PDF),
        (PNG_BYTES, MediaType.PNG),
        (JPEG_BYTES, MediaType.JPEG),
        (TIFF_BYTES, MediaType.TIFF),
        (b"MM\x00*" + b"\x00" * 16, MediaType.TIFF),
        (ZIP_BYTES, None),
        (b"plain text, declared as a pdf", None),
    ],
)
def test_sniff_media_type_reads_bytes_not_extensions(
    data: bytes, expected: MediaType | None
) -> None:
    assert sniff_media_type(data) is expected


def test_pdf_signature_is_accepted_within_a_short_preamble_only() -> None:
    assert sniff_media_type(b"\x00" * 64 + make_pdf(1)) is MediaType.PDF
    assert sniff_media_type(b"\x00" * 4096 + make_pdf(1)) is None


def test_declared_extension_must_agree_with_the_sniffed_type() -> None:
    assert extension_agrees(MediaType.JPEG, "jpeg")
    assert extension_agrees(MediaType.JPEG, ".JPG")
    assert extension_agrees(MediaType.PDF, None)  # nothing declared: the bytes already decided
    assert not extension_agrees(MediaType.PDF, "png")


def test_a_png_renamed_to_pdf_is_rejected() -> None:
    verdict = accept(PNG_BYTES, declared_media_type="application/pdf", declared_extension="pdf")
    assert verdict.decision is Decision.REJECT
    assert verdict.reason_code is ReasonCode.MEDIA_TYPE_MISMATCH
    assert verdict.media_type is MediaType.PNG


def test_extension_mismatch_is_rejected_even_when_the_media_type_agrees() -> None:
    verdict = accept(PNG_BYTES, declared_media_type="image/png", declared_extension="pdf")
    assert verdict.reason_code is ReasonCode.EXTENSION_MISMATCH


def test_unsupported_type_is_rejected() -> None:
    verdict = accept(ZIP_BYTES)
    assert verdict.decision is Decision.REJECT
    assert verdict.reason_code is ReasonCode.UNSUPPORTED_MEDIA_TYPE


def test_a_type_outside_the_allowlist_is_rejected_even_when_recognised() -> None:
    limits = ValidationLimits(allowed_media_types=frozenset({MediaType.PDF}))
    verdict = validate_source(PNG_BYTES, scan=clean_verdict(), limits=limits)
    assert verdict.reason_code is ReasonCode.UNSUPPORTED_MEDIA_TYPE


# ------------------------------------------------------------------------- size and pages


def test_size_cap_is_checked_on_the_object_head_before_download() -> None:
    assert check_size(5000, LIMITS) is ReasonCode.SIZE_CAP_EXCEEDED
    assert check_size(0, LIMITS) is ReasonCode.EMPTY_OBJECT
    assert check_size(100, LIMITS) is None


def test_oversize_payload_is_rejected() -> None:
    verdict = accept(make_pdf(1, body=b"\x00" * 5000))
    assert verdict.decision is Decision.REJECT
    assert verdict.reason_code is ReasonCode.SIZE_CAP_EXCEEDED


def test_empty_object_is_rejected() -> None:
    verdict = accept(b"")
    assert verdict.reason_code is ReasonCode.EMPTY_OBJECT


@pytest.mark.parametrize("pages", [1, 3, 10])
def test_page_estimate_counts_page_objects(pages: int) -> None:
    assert estimate_pdf_pages(make_pdf(pages)) == pages


def test_page_estimate_is_none_when_the_structure_hides_it() -> None:
    assert estimate_pdf_pages(b"%PDF-1.7\nobject streams only\n%%EOF") is None


def test_page_estimate_takes_the_declared_count_when_it_is_larger() -> None:
    bomb = b"%PDF-1.7\n1 0 obj\n<< /Type /Pages /Count 9000000 >>\nendobj\n%%EOF"
    assert estimate_pdf_pages(bomb) == 9000000


def test_page_bomb_is_rejected() -> None:
    verdict = accept(make_pdf(1, body=b"1 0 obj\n<< /Type /Pages /Count 400 >>\nendobj\n"))
    assert verdict.decision is Decision.REJECT
    assert verdict.reason_code is ReasonCode.PAGE_CAP_EXCEEDED
    assert verdict.page_estimate == 400


def test_images_count_as_one_page() -> None:
    verdict = accept(PNG_BYTES)
    assert verdict.decision is Decision.ACCEPT
    assert verdict.page_estimate == 1


def test_job_caps_may_lower_but_never_raise_the_operator_caps() -> None:
    base = ValidationLimits(max_pages=100, max_duration_seconds=600)
    narrowed = base.narrowed(max_pages=10, max_duration_seconds=60)
    assert (narrowed.max_pages, narrowed.max_duration_seconds) == (10, 60)
    widened = base.narrowed(max_pages=100000, max_duration_seconds=100000)
    assert (widened.max_pages, widened.max_duration_seconds) == (100, 600)
    unset = base.narrowed(max_pages=None, max_duration_seconds=None)
    assert (unset.max_pages, unset.max_duration_seconds) == (100, 600)


# ----------------------------------------------------------------- the antivirus gate


def test_no_antivirus_verdict_quarantines() -> None:
    verdict = validate_source(make_pdf(1), scan=None, limits=LIMITS)
    assert verdict.decision is Decision.QUARANTINE
    assert verdict.reason_code is ReasonCode.ANTIVIRUS_VERDICT_MISSING
    assert not verdict.accepted


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        (ScanState.UNAVAILABLE, ReasonCode.ANTIVIRUS_UNAVAILABLE),
        (ScanState.ERROR, ReasonCode.ANTIVIRUS_ERROR),
        (ScanState.INFECTED, ReasonCode.ANTIVIRUS_INFECTED),
    ],
)
def test_every_non_clean_scan_state_quarantines(state: ScanState, reason: ReasonCode) -> None:
    verdict = validate_source(make_pdf(1), scan=clean_verdict(state=state), limits=LIMITS)
    assert verdict.decision is Decision.QUARANTINE
    assert verdict.reason_code is reason


def test_only_a_clean_verdict_can_produce_an_acceptance() -> None:
    verdict = accept(make_pdf(2), declared_media_type="application/pdf", declared_extension="pdf")
    assert verdict.accepted
    assert verdict.scan_state is ScanState.CLEAN


def test_the_gate_is_checked_before_the_media_type() -> None:
    # A spoofed, unsupported file with no scanner verdict quarantines rather than being
    # "rejected": the document is unscanned, and that is the stronger statement.
    verdict = validate_source(ZIP_BYTES, scan=None, limits=LIMITS)
    assert verdict.decision is Decision.QUARANTINE


def test_a_scanner_that_raises_is_the_same_as_no_scanner() -> None:
    from conftest import FakeAntivirus

    scanner = FakeAntivirus(raises=True)
    assert (
        scan_or_quarantine(
            scanner, b"x", tenant_id=TenantId("t"), correlation_id=CorrelationId("c-123456")
        )
        is None
    )
    assert scanner.calls == 1


def test_a_missing_scanner_client_is_the_same_as_no_scanner() -> None:
    assert (
        scan_or_quarantine(
            None, b"x", tenant_id=TenantId("t"), correlation_id=CorrelationId("c-123456")
        )
        is None
    )


def test_scan_verdict_requires_a_scanner_id() -> None:
    with pytest.raises(ValueError):
        ScanVerdict(state=ScanState.CLEAN, scanner_id="  ")


# --------------------------------------------------------------- encryption and checksum


def test_encrypted_pdf_is_rejected() -> None:
    verdict = accept(make_pdf(1, encrypted=True))
    assert verdict.decision is Decision.REJECT
    assert verdict.reason_code is ReasonCode.ENCRYPTED_DOCUMENT


def test_encryption_detection_is_independent_of_validation() -> None:
    assert looks_encrypted_pdf(make_pdf(1, encrypted=True))
    assert not looks_encrypted_pdf(make_pdf(1))


def test_checksum_has_the_shape_the_provenance_contract_requires() -> None:
    checksum = sha256_checksum(b"abc")
    assert checksum.startswith("sha256:")
    assert len(checksum) == 71
    assert accept(make_pdf(1)).checksum == sha256_checksum(make_pdf(1))


# ------------------------------------------------------------------------- sensitivity


@pytest.mark.parametrize("value", [None, "", "unknown-level", 42])
def test_absent_or_unknown_sensitivity_becomes_sensitive(value: object) -> None:
    verdict = accept(make_pdf(1), sensitivity=value)
    assert verdict.sensitivity is Sensitivity.SENSITIVE


def test_a_declared_sensitivity_is_kept() -> None:
    assert accept(make_pdf(1), sensitivity="internal").sensitivity is Sensitivity.INTERNAL


# -------------------------------------------------------------------------- log fields


def test_verdict_log_fields_carry_codes_and_counts_only() -> None:
    fields = accept(make_pdf(1)).log_fields()
    assert set(fields) == {
        "decision",
        "reason_code",
        "size_bytes",
        "media_type",
        "page_estimate",
        "scan_state",
        "scanner_id",
        "sensitivity",
    }
    assert "checksum" not in fields

"""Upload validation and the fail-closed quarantine decision.

Order inside this module is part of the contract: size → antivirus → real media type →
encryption → page estimate. The antivirus gate sits before anything parses the bytes, and
**no verdict means quarantine**: a missing, unavailable or errored scanner can never produce an
accepted document. There is no flag to turn that off.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Protocol, runtime_checkable

from docagent_shared.evidence import Sensitivity
from docagent_shared.ids import CorrelationId, TenantId
from pydantic import BaseModel, ConfigDict, Field, field_validator

MIB = 1024 * 1024


class MediaType(StrEnum):
    PDF = "application/pdf"
    PNG = "image/png"
    JPEG = "image/jpeg"
    TIFF = "image/tiff"


# Magic bytes, checked at offset 0 unless noted. The declared extension and declared media type
# are hints from the API; only these bytes decide.
_MAGIC: tuple[tuple[bytes, MediaType], ...] = (
    (b"\x89PNG\r\n\x1a\n", MediaType.PNG),
    (b"\xff\xd8\xff", MediaType.JPEG),
    (b"II*\x00", MediaType.TIFF),
    (b"MM\x00*", MediaType.TIFF),
)
_PDF_MAGIC = b"%PDF-"
# Readers tolerate a short preamble before %PDF-; so do we, but only a short one.
_PDF_MAGIC_WINDOW = 1024

EXTENSIONS: Mapping[MediaType, frozenset[str]] = {
    MediaType.PDF: frozenset({"pdf"}),
    MediaType.PNG: frozenset({"png"}),
    MediaType.JPEG: frozenset({"jpg", "jpeg"}),
    MediaType.TIFF: frozenset({"tif", "tiff"}),
}

_ENCRYPT_RE = re.compile(rb"/Encrypt\s*[\d<]")
_PAGE_OBJECT_RE = re.compile(rb"/Type\s*/Page(?![a-zA-Z])")
_PAGES_COUNT_RE = re.compile(rb"/Type\s*/Pages\b[^>]{0,400}?/Count\s+(\d+)", re.DOTALL)
_COUNT_PAGES_RE = re.compile(rb"/Count\s+(\d+)[^>]{0,400}?/Type\s*/Pages\b", re.DOTALL)


class ScanState(StrEnum):
    CLEAN = "clean"
    INFECTED = "infected"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


class ScanVerdict(BaseModel):
    """What the scanner said. No filename, no signature text — an identifier and a state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: ScanState
    scanner_id: str
    signature_version: str | None = None
    duration_ms: int = Field(default=0, ge=0)

    @field_validator("scanner_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("scanner_id must be a non-empty identifier")
        return value


@runtime_checkable
class AntivirusPort(Protocol):
    """Returns None when the scanner could not be reached. None is a quarantine, not a retry."""

    def scan(
        self, data: bytes, *, tenant_id: TenantId, correlation_id: CorrelationId
    ) -> ScanVerdict | None: ...


class Decision(StrEnum):
    ACCEPT = "accept"
    QUARANTINE = "quarantine"
    REJECT = "reject"


class ReasonCode(StrEnum):
    ACCEPTED = "accepted"
    EMPTY_OBJECT = "empty_object"
    SIZE_CAP_EXCEEDED = "size_cap_exceeded"
    ANTIVIRUS_VERDICT_MISSING = "antivirus_verdict_missing"
    ANTIVIRUS_UNAVAILABLE = "antivirus_unavailable"
    ANTIVIRUS_ERROR = "antivirus_error"
    ANTIVIRUS_INFECTED = "antivirus_infected"
    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    MEDIA_TYPE_MISMATCH = "media_type_mismatch"
    EXTENSION_MISMATCH = "extension_mismatch"
    ENCRYPTED_DOCUMENT = "encrypted_document"
    PAGE_CAP_EXCEEDED = "page_cap_exceeded"


class ValidationLimits(BaseModel):
    """Per-file caps. A job may lower them; nothing may raise them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_bytes: int = Field(default=50 * MIB, ge=1)
    max_pages: int = Field(default=300, ge=1)
    max_duration_seconds: int = Field(default=900, ge=1)
    allowed_media_types: frozenset[MediaType] = frozenset(MediaType)

    @field_validator("allowed_media_types")
    @classmethod
    def _non_empty(cls, value: frozenset[MediaType]) -> frozenset[MediaType]:
        if not value:
            raise ValueError("at least one media type must be allowed")
        return value

    def narrowed(
        self, *, max_pages: int | None, max_duration_seconds: int | None
    ) -> ValidationLimits:
        """Apply job-supplied caps, keeping the stricter value of the two in every case."""
        return self.model_copy(
            update={
                "max_pages": min(self.max_pages, max_pages or self.max_pages),
                "max_duration_seconds": min(
                    self.max_duration_seconds,
                    max_duration_seconds or self.max_duration_seconds,
                ),
            }
        )


class ValidationVerdict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: Decision
    reason_code: ReasonCode
    size_bytes: int = Field(ge=0)
    sensitivity: Sensitivity
    checksum: str | None = None
    media_type: MediaType | None = None
    page_estimate: int | None = Field(default=None, ge=0)
    scan_state: ScanState | None = None
    scanner_id: str | None = None

    @field_validator("checksum")
    @classmethod
    def _checksum_shape(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
            raise ValueError("checksum must be 'sha256:<64 hex chars>'")
        return value

    @property
    def accepted(self) -> bool:
        return self.decision is Decision.ACCEPT

    def log_fields(self) -> dict[str, object]:
        return {
            "decision": self.decision.value,
            "reason_code": self.reason_code.value,
            "size_bytes": self.size_bytes,
            "media_type": self.media_type.value if self.media_type else None,
            "page_estimate": self.page_estimate,
            "scan_state": self.scan_state.value if self.scan_state else None,
            "scanner_id": self.scanner_id,
            "sensitivity": self.sensitivity.value,
        }


def sha256_checksum(data: bytes) -> str:
    """`sha256:<hex>`, the exact shape `schemas/common/provenance.json` requires."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sniff_media_type(data: bytes) -> MediaType | None:
    """The real media type from magic bytes. The extension is never trusted."""
    for magic, media_type in _MAGIC:
        if data.startswith(magic):
            return media_type
    if _PDF_MAGIC in data[:_PDF_MAGIC_WINDOW]:
        return MediaType.PDF
    return None


def extension_agrees(media_type: MediaType, declared_extension: str | None) -> bool:
    """True when no extension was declared: the sniffed type already decided."""
    if declared_extension is None:
        return True
    return declared_extension.lower().lstrip(".") in EXTENSIONS[media_type]


def looks_encrypted_pdf(data: bytes) -> bool:
    """A PDF with an /Encrypt dictionary cannot be text-extracted without its password, so it is
    refused rather than half-processed. False positives fail closed, which is the right side."""
    return bool(_ENCRYPT_RE.search(data))


def estimate_pdf_pages(data: bytes) -> int | None:
    """Cheap pre-flight page count, or None when the structure hides it (compressed xref).

    Deliberately the *maximum* of the page objects found and any declared /Count: a page bomb
    declares a huge count, a malformed file under-declares it, and the conservative reading
    catches both. The authoritative cap is still enforced page by page during extraction, so an
    undetectable count can never turn into unbounded work.
    """
    objects = len(_PAGE_OBJECT_RE.findall(data))
    declared = [
        int(match)
        for pattern in (_PAGES_COUNT_RE, _COUNT_PAGES_RE)
        for match in pattern.findall(data)
    ]
    candidates = [value for value in [objects, *declared] if value > 0]
    if not candidates:
        return None
    return max(candidates)


def check_size(size_bytes: int, limits: ValidationLimits) -> ReasonCode | None:
    """Pre-download gate: refuse on the object head, before any byte reaches the worker."""
    if size_bytes <= 0:
        return ReasonCode.EMPTY_OBJECT
    if size_bytes > limits.max_bytes:
        return ReasonCode.SIZE_CAP_EXCEEDED
    return None


def _scan_outcome(scan: ScanVerdict | None) -> tuple[Decision, ReasonCode] | None:
    """The fail-closed antivirus gate. Only ScanState.CLEAN returns None (meaning: continue)."""
    if scan is None:
        return Decision.QUARANTINE, ReasonCode.ANTIVIRUS_VERDICT_MISSING
    match scan.state:
        case ScanState.CLEAN:
            return None
        case ScanState.INFECTED:
            return Decision.QUARANTINE, ReasonCode.ANTIVIRUS_INFECTED
        case ScanState.UNAVAILABLE:
            return Decision.QUARANTINE, ReasonCode.ANTIVIRUS_UNAVAILABLE
        case _:
            return Decision.QUARANTINE, ReasonCode.ANTIVIRUS_ERROR


def validate_source(
    data: bytes,
    *,
    scan: ScanVerdict | None,
    limits: ValidationLimits,
    declared_media_type: str | None = None,
    declared_extension: str | None = None,
    sensitivity: object = None,
) -> ValidationVerdict:
    """Validate downloaded bytes. Never raises on untrusted input: it returns a verdict.

    `sensitivity` is resolved fail-closed — absent or unknown becomes SENSITIVE, which is what
    downstream units read to keep the document away from any non-local model.
    """
    resolved_sensitivity = Sensitivity.resolve(sensitivity)
    size_bytes = len(data)
    checksum = sha256_checksum(data) if data else None

    def verdict(
        decision: Decision,
        reason: ReasonCode,
        *,
        media_type: MediaType | None = None,
        page_estimate: int | None = None,
    ) -> ValidationVerdict:
        return ValidationVerdict(
            decision=decision,
            reason_code=reason,
            size_bytes=size_bytes,
            sensitivity=resolved_sensitivity,
            checksum=checksum,
            media_type=media_type,
            page_estimate=page_estimate,
            scan_state=scan.state if scan else None,
            scanner_id=scan.scanner_id if scan else None,
        )

    size_reason = check_size(size_bytes, limits)
    if size_reason is not None:
        return verdict(Decision.REJECT, size_reason)

    gate = _scan_outcome(scan)
    if gate is not None:
        return verdict(*gate)

    media_type = sniff_media_type(data)
    if media_type is None or media_type not in limits.allowed_media_types:
        return verdict(Decision.REJECT, ReasonCode.UNSUPPORTED_MEDIA_TYPE, media_type=media_type)
    if declared_media_type is not None and declared_media_type.strip().lower() != media_type.value:
        return verdict(Decision.REJECT, ReasonCode.MEDIA_TYPE_MISMATCH, media_type=media_type)
    if not extension_agrees(media_type, declared_extension):
        return verdict(Decision.REJECT, ReasonCode.EXTENSION_MISMATCH, media_type=media_type)

    page_estimate: int | None = None
    if media_type is MediaType.PDF:
        if looks_encrypted_pdf(data):
            return verdict(Decision.REJECT, ReasonCode.ENCRYPTED_DOCUMENT, media_type=media_type)
        page_estimate = estimate_pdf_pages(data)
    else:
        page_estimate = 1

    if page_estimate is not None and page_estimate > limits.max_pages:
        return verdict(
            Decision.REJECT,
            ReasonCode.PAGE_CAP_EXCEEDED,
            media_type=media_type,
            page_estimate=page_estimate,
        )
    return verdict(
        Decision.ACCEPT, ReasonCode.ACCEPTED, media_type=media_type, page_estimate=page_estimate
    )


def scan_or_quarantine(
    antivirus: AntivirusPort | None,
    data: bytes,
    *,
    tenant_id: TenantId,
    correlation_id: CorrelationId,
) -> ScanVerdict | None:
    """Call the scanner, turning any failure into None. No scanner, no processing."""
    if antivirus is None:
        return None
    try:
        return antivirus.scan(data, tenant_id=tenant_id, correlation_id=correlation_id)
    except Exception:  # noqa: BLE001 - fail closed: any scanner failure means no verdict.
        # The exception text could carry a path; only the absence of a verdict is propagated.
        return None


__all__ = [
    "EXTENSIONS",
    "MIB",
    "AntivirusPort",
    "Decision",
    "MediaType",
    "ReasonCode",
    "ScanState",
    "ScanVerdict",
    "ValidationLimits",
    "ValidationVerdict",
    "check_size",
    "estimate_pdf_pages",
    "extension_agrees",
    "looks_encrypted_pdf",
    "scan_or_quarantine",
    "sha256_checksum",
    "sniff_media_type",
    "validate_source",
]

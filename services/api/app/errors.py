"""The error envelope and the API-plane error types.

Every code here exists verbatim in `packages/contracts/schemas/common/error.json`; the contract is
the source of truth and `tests/unit/test_error_envelope.py` fails if the two drift. Messages are
client-safe by construction: they are written here, never composed from submitted input.
"""

from __future__ import annotations

from typing import Any, ClassVar, Final

from docagent_shared import (
    AuthorizationError,
    ChunkingError,
    CorpusBlockedError,
    DocAgentError,
    EmbeddingBudgetError,
    EmbeddingError,
    FieldInvariantError,
    NoEvidenceError,
    RenderError,
    RetrievalBudgetError,
    StructureSelectionError,
    TenantIsolationError,
)


class ApiError(DocAgentError):
    """A domain error with the HTTP mapping the API plane owns. No traceback ever escapes."""

    code: ClassVar[str] = "internal_error"
    http_status: ClassVar[int] = 500
    # False for every authorization, isolation and policy refusal: retrying cannot help.
    retryable: ClassVar[bool] = False


class ValidationFailed(ApiError):
    code = "validation_failed"
    http_status = 422


class NotFound(ApiError):
    """Also returned when the caller may not read an existing object: see `documents.service`."""

    code = "not_found"
    http_status = 404


class Conflict(ApiError):
    code = "conflict"
    http_status = 409


class ReviewRequired(ApiError):
    code = "review_required"
    http_status = 409


class ExportPending(Conflict):
    """The export is queued or rendering. Retryable: the browser polls until it settles."""

    retryable = True


class ExportRenderFailed(Conflict):
    """The worker settled the export as failed. Not retryable: polling again changes nothing.

    A `Conflict` (409) with its own stable code, so a client that stops on `render_failed` and
    one that reads `reason_code=export_failed` both see the same answer."""

    code = "render_failed"
    http_status = 409


class RunClaimHeld(Conflict):
    """A live lease on a run is held by another worker. **423, deliberately not 409.**

    A conflict asks the caller to change something; a lock clears on its own. The worker must
    requeue the delivery and try again once the lease expires, which is exactly what its
    classification of 423 as transient does. Returning `claimed: false` instead would make the
    consumer acknowledge and drop a run nobody has completed.

    It keeps the `conflict` CODE rather than inventing one, because the code vocabulary is
    enumerated in `packages/contracts/schemas/common/error.json` and that file is the lead's: a
    code the contract does not know would be a client-visible value no generated client could
    handle. The specificity lives in `reason_code=lease_held`, and `retryable` is True so the
    envelope says so even to a client that does not special-case the status.
    """

    http_status = 423
    retryable = True


class QuotaExceeded(ApiError):
    code = "quota_exceeded"
    http_status = 429
    retryable = True


class BackPressureActive(ApiError):
    code = "back_pressure_active"
    http_status = 429
    retryable = True


class PayloadTooLarge(ApiError):
    code = "payload_too_large"
    http_status = 413


class UnsupportedMediaType(ApiError):
    code = "unsupported_media_type"
    http_status = 415


class PageLimitExceeded(ApiError):
    code = "page_limit_exceeded"
    http_status = 413


class DurationLimitExceeded(ApiError):
    code = "duration_limit_exceeded"
    http_status = 400


class DocumentQuarantined(ApiError):
    code = "document_quarantined"
    http_status = 409


class AntivirusUnavailable(ApiError):
    """Fail closed: the document stays in quarantine; there is no "scan skipped" path."""

    code = "antivirus_unavailable"
    http_status = 503
    retryable = True


class StorageUnavailable(ApiError):
    """The uploaded bytes could not be written to the object gateway, so there is no document.

    Fail closed in the strongest sense available on this route: nothing is recorded. A document
    row whose bytes were never stored is worse than a refused upload, because the row claims a
    state and the OCR job that follows it reads an object that does not exist.

    One client-facing code covers an unreachable gateway, a 5xx and a 403. The client cannot act
    on the difference — all three mean "retry" — while the operator distinction (a credential or
    a region, versus an outage) is carried by `document.upload.storage_refused` in the log, which
    names the environment **variables** and never their values.
    """

    code = "storage_unavailable"
    http_status = 503
    retryable = True


class ProviderNotActivated(ApiError):
    code = "provider_not_activated"
    http_status = 409


class ProviderUnavailable(ApiError):
    """Never a cue to try another provider: no silent fallback, ever."""

    code = "provider_unavailable"
    http_status = 502


class ProviderBudgetExceeded(ApiError):
    code = "provider_budget_exceeded"
    http_status = 429


class EndpointRefused(ApiError):
    """A tenant-supplied outbound endpoint failed the SSRF gate. In doubt, refuse."""

    code = "endpoint_refused"
    http_status = 400


class ErasureIncomplete(ApiError):
    """A store could not prove erasure: the request stays open and access stays blocked."""

    code = "erasure_incomplete"
    http_status = 409


class InternalError(ApiError):
    code = "internal_error"
    http_status = 500


# Shared domain errors carry their own stable codes; the API plane only adds the HTTP mapping.
_SHARED_STATUS: Final[dict[str, int]] = {
    AuthorizationError.code: 403,
    TenantIsolationError.code: 403,
    CorpusBlockedError.code: 409,
    RetrievalBudgetError.code: 429,
    NoEvidenceError.code: 200,  # "insufficient evidence" is an answer, not a failure
    ChunkingError.code: 500,
    EmbeddingError.code: 502,
    EmbeddingBudgetError.code: 429,
    StructureSelectionError.code: 500,
    RenderError.code: 500,
    FieldInvariantError.code: 422,
}

_SHARED_RETRYABLE: Final[frozenset[str]] = frozenset(
    {RetrievalBudgetError.code, EmbeddingError.code, EmbeddingBudgetError.code}
)

MAX_MESSAGE_LENGTH: Final[int] = 512


def http_status_for(error: BaseException) -> int:
    if isinstance(error, ApiError):
        return error.http_status
    if isinstance(error, DocAgentError):
        return _SHARED_STATUS.get(error.code, 500)
    return 500


def is_retryable(error: BaseException) -> bool:
    if isinstance(error, ApiError):
        return error.retryable
    if isinstance(error, DocAgentError):
        return error.code in _SHARED_RETRYABLE
    return False


def error_envelope(
    error: BaseException,
    *,
    correlation_id: str,
    retry_after_seconds: int | None = None,
) -> dict[str, Any]:
    """`{code, message, retryable, correlation_id, details?}` — the one error shape.

    An unexpected exception becomes `internal_error` with a fixed message: a raw `str(exc)` could
    carry a filename, a connection string or a fragment of document text.
    """
    if isinstance(error, DocAgentError):
        code = error.code
        message = error.message[:MAX_MESSAGE_LENGTH]
        details = _safe_details(error.details)
    else:
        code = InternalError.code
        message = "internal error"
        details = {}

    envelope: dict[str, Any] = {
        "code": code,
        "message": message,
        "retryable": is_retryable(error),
        "correlation_id": correlation_id,
    }
    if retry_after_seconds is not None:
        envelope["retry_after_seconds"] = max(0, int(retry_after_seconds))
    if details:
        envelope["details"] = details
    return envelope


def _safe_details(details: dict[str, Any]) -> dict[str, Any]:
    """Identifiers, counts, booleans and field NAMES only; a detail quoting a value would leak it."""
    safe: dict[str, Any] = {}
    for key, value in details.items():
        if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
            safe[key] = value
        elif isinstance(value, str):
            safe[key] = value[:128]
        elif isinstance(value, (list, tuple, frozenset, set)):
            safe[key] = ",".join(sorted(str(item)[:32] for item in value))[:128]
        else:
            safe[key] = type(value).__name__
    return safe


__all__ = [
    "MAX_MESSAGE_LENGTH",
    "AntivirusUnavailable",
    "ApiError",
    "BackPressureActive",
    "Conflict",
    "DocumentQuarantined",
    "DurationLimitExceeded",
    "EndpointRefused",
    "ErasureIncomplete",
    "ExportPending",
    "ExportRenderFailed",
    "InternalError",
    "NotFound",
    "PageLimitExceeded",
    "PayloadTooLarge",
    "ProviderBudgetExceeded",
    "ProviderNotActivated",
    "ProviderUnavailable",
    "QuotaExceeded",
    "ReviewRequired",
    "RunClaimHeld",
    "StorageUnavailable",
    "UnsupportedMediaType",
    "ValidationFailed",
    "error_envelope",
    "http_status_for",
    "is_retryable",
]

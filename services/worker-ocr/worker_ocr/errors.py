"""Typed errors for the OCR worker. Each carries a stable `code` used verbatim in logs and
callbacks. Messages and details hold identifiers, counts and codes only — never document text,
never a filename."""

from __future__ import annotations

from typing import ClassVar

from docagent_shared.errors import DocAgentError, FieldInvariantError


class OcrWorkerError(DocAgentError):
    code: ClassVar[str] = "ocr_worker_error"


class JobContractError(OcrWorkerError):
    # Raised instead of letting a pydantic ValidationError surface: that error echoes the
    # rejected input, which would put a content field's value straight into a log line.
    code: ClassVar[str] = "ocr_job_contract_violated"


class SourceRejectedError(OcrWorkerError):
    code: ClassVar[str] = "source_rejected"


class QuarantineRequiredError(OcrWorkerError):
    code: ClassVar[str] = "quarantine_required"


class PageBudgetExceededError(OcrWorkerError):
    code: ClassVar[str] = "page_budget_exceeded"


class DurationBudgetExceededError(OcrWorkerError):
    code: ClassVar[str] = "duration_budget_exceeded"


class OcrEngineUnavailableError(OcrWorkerError):
    code: ClassVar[str] = "ocr_engine_unavailable"


class OcrLanguageUnavailableError(OcrWorkerError):
    # The job named a language this image holds no model for. Distinct from
    # `ocr_engine_unavailable` because the remedy differs and an operator must be able to tell
    # them apart: one means "add a language pack", the other "the engine is missing".
    # There is no fallback to another language. A French page recognised with an English model
    # returns fluent, high-confidence, wrongly-accented text, and no confidence threshold
    # catches it — the two share a script. So the page fails loudly instead.
    code: ClassVar[str] = "ocr_language_unavailable"


class ModelRefNotLocalError(OcrWorkerError):
    # Zero egress: weights are baked at build time. A remote model reference is a configuration
    # bug, and fetching it at runtime is the exact behaviour this worker must never have.
    code: ClassVar[str] = "ocr_model_ref_not_local"


class WorkerConfigError(OcrWorkerError):
    code: ClassVar[str] = "worker_config_invalid"


class ProvenanceMissingError(FieldInvariantError):
    # The invariant of the whole unit: a block that cannot be traced to document, version, hash,
    # page and block id must not exist, because every downstream citation depends on that chain.
    code: ClassVar[str] = "provenance_missing"


class ProvenanceMismatchError(FieldInvariantError):
    code: ClassVar[str] = "provenance_mismatch"


__all__ = [
    "DurationBudgetExceededError",
    "JobContractError",
    "ModelRefNotLocalError",
    "OcrEngineUnavailableError",
    "OcrLanguageUnavailableError",
    "OcrWorkerError",
    "PageBudgetExceededError",
    "ProvenanceMismatchError",
    "ProvenanceMissingError",
    "QuarantineRequiredError",
    "SourceRejectedError",
    "WorkerConfigError",
]

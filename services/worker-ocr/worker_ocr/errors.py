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
    "OcrWorkerError",
    "PageBudgetExceededError",
    "ProvenanceMismatchError",
    "ProvenanceMissingError",
    "QuarantineRequiredError",
    "SourceRejectedError",
    "WorkerConfigError",
]

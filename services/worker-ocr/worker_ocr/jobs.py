"""The `docagent.ocr` message, parsed defensively.

The queue carries references only (`packages/contracts/queues/ocr.jobs.json` plus the
`noContentFields` guard in `_queue-envelope.json`). This module re-enforces that at the consumer
side: a message carrying a content field is refused before pydantic ever sees it, because a
pydantic ValidationError echoes the rejected input and would copy document text into a log.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Self

from docagent_shared.ids import CorrelationId, DocumentId, RunId, TenantId, VersionId
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import JobContractError

# Mirrors `_queue-envelope.json#/$defs/noContentFields`. A producer that adds one of these is
# broken; the message is dropped to the DLQ and the value is never read.
FORBIDDEN_FIELDS = frozenset(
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
    }
)

_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_LANGUAGE_RE = re.compile(r"^[a-z]{2}$")
MAX_LANGUAGES = 4


class OcrProfile(StrEnum):
    NATIVE_FIRST = "native-first"
    FORCE_OCR = "force-ocr"
    NATIVE_ONLY = "native-only"


def _reject_content_fields(payload: Mapping[str, Any], *, where: str) -> None:
    present = sorted(FORBIDDEN_FIELDS.intersection(payload))
    if present:
        # Field names only. The values are deliberately not read, not logged, not echoed.
        raise JobContractError(
            "queue message carries forbidden content fields",
            location=where,
            forbidden_fields=present,
        )


class JobIdentity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: TenantId
    correlation_id: CorrelationId
    user_id: str | None = None
    service_id: str | None = None
    job_id: str | None = None
    run_id: RunId | None = None
    acl_version: str | None = None

    @field_validator("tenant_id")
    @classmethod
    def _tenant_pattern(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError("tenant_id must match ^[A-Za-z0-9_-]+$")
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
        """Identifier-only fields. `user_id` is omitted: in some deployments it is an email."""
        return {
            "tenant_id": self.tenant_id,
            "correlation_id": self.correlation_id,
            "run_id": self.run_id,
            "job_id": self.job_id,
            "caller_kind": "service" if self.service_id else "user",
        }


class OcrJob(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    identity: JobIdentity
    document_id: DocumentId
    version_id: VersionId
    object_ref: str = Field(min_length=1, max_length=512)
    ocr_profile: OcrProfile
    attempt: int = Field(ge=1)
    languages: tuple[str, ...] = ()
    max_pages: int | None = Field(default=None, ge=1)
    max_duration_seconds: int | None = Field(default=None, ge=1)

    @field_validator("document_id", "version_id")
    @classmethod
    def _id_shape(cls, value: str) -> str:
        if not value.strip() or len(value) > 64:
            raise ValueError("must be a non-empty identifier of at most 64 characters")
        return value

    @field_validator("object_ref")
    @classmethod
    def _storage_key_not_url(cls, value: str) -> str:
        # A presigned URL on the bus is a credential on the bus. Storage keys only.
        if "://" in value or value.lower().startswith(("http", "s3:", "//")):
            raise ValueError("object_ref must be a storage key, not a URL")
        return value

    @field_validator("languages")
    @classmethod
    def _language_tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > MAX_LANGUAGES:
            raise ValueError(f"at most {MAX_LANGUAGES} language hints")
        for tag in value:
            if not _LANGUAGE_RE.match(tag):
                raise ValueError("language tags must match ^[a-z]{2}$")
        return value

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> Self:
        """Parse a decoded message. Raises JobContractError, which never echoes input values."""
        if not isinstance(payload, Mapping):
            raise JobContractError("queue message must be a JSON object")
        _reject_content_fields(payload, where="root")
        identity = payload.get("identity")
        if isinstance(identity, Mapping):
            _reject_content_fields(identity, where="identity")
        try:
            return cls.model_validate(dict(payload))
        except JobContractError:
            raise
        except Exception as exc:  # noqa: BLE001 - any validator error must become
            # JobContractError; pydantic's own message echoes the rejected input.
            raise JobContractError(
                "queue message failed the ocr.jobs contract",
                invalid_fields=_error_locations(exc),
            ) from None  # `from None`: the original message quotes the rejected input.

    @classmethod
    def from_bytes(cls, raw: bytes) -> Self:
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise JobContractError("queue message is not valid UTF-8 JSON") from None
        if not isinstance(decoded, Mapping):
            raise JobContractError("queue message must be a JSON object")
        return cls.from_payload(decoded)

    def log_fields(self) -> dict[str, object]:
        return self.identity.log_fields() | {
            "document_id": self.document_id,
            "version_id": self.version_id,
            "ocr_profile": self.ocr_profile.value,
            "attempt": self.attempt,
            "language_hint_count": len(self.languages),
        }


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
    except Exception:  # noqa: BLE001 - log fields are best-effort; a malformed
        # errors() payload must not escape as an exception carrying input values.
        return []
    return sorted(set(out))


__all__ = ["FORBIDDEN_FIELDS", "MAX_LANGUAGES", "JobIdentity", "OcrJob", "OcrProfile"]

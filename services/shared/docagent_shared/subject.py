"""The subject: the user's own question, classified. Its raw text is personal data."""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .errors import FieldInvariantError

# Below this confidence the selector must fall back to the baseline template (contract 6.2).
LOW_CONFIDENCE_THRESHOLD: float = 0.45

_LANGUAGE_RE = re.compile(r"^[a-z]{2}(-[a-z]{2})?$")


class SubjectIntent(StrEnum):
    SUMMARIZE = "summarize"
    COMPARE = "compare"
    AUDIT = "audit"
    EXTRACT = "extract"
    TIMELINE = "timeline"
    RISK = "risk"
    PROCEDURE = "procedure"
    DECISION = "decision"
    UNKNOWN = "unknown"


class SubjectDomain(StrEnum):
    LEGAL = "legal"
    FINANCE = "finance"
    HR = "hr"
    TECHNICAL = "technical"
    MEDICAL = "medical"
    ADMINISTRATIVE = "administrative"
    GENERAL = "general"


class Subject(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(repr=False)  # user question: kept out of every repr, str and log line
    language: str
    intent: SubjectIntent
    domain: SubjectDomain
    entities: tuple[str, ...] = Field(repr=False)  # derived from the question, so equally personal
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator("text")
    @classmethod
    def _text_present(cls, value: str) -> str:
        if not value.strip():
            raise FieldInvariantError("subject text must not be empty")
        return value

    @field_validator("entities")
    @classmethod
    def _entities_clean(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not entity.strip() for entity in value):
            raise FieldInvariantError("subject entities must not contain blank terms")
        if len(set(value)) != len(value):
            raise FieldInvariantError("subject entities must be deduplicated")
        return value

    @field_validator("language")
    @classmethod
    def _language_tag(cls, value: str) -> str:
        normalised = value.strip().lower()
        if not _LANGUAGE_RE.match(normalised):
            raise ValueError("language must be a BCP-47-style tag such as 'fr', 'ar' or 'en'")
        return normalised

    def __repr__(self) -> str:
        return (
            f"Subject(language={self.language!r}, intent={self.intent.value!r}, "
            f"domain={self.domain.value!r}, confidence={self.confidence!r}, "
            f"text_chars={len(self.text)}, entity_count={len(self.entities)})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    @property
    def is_low_confidence(self) -> bool:
        return self.confidence < LOW_CONFIDENCE_THRESHOLD

    def log_fields(self) -> dict[str, object]:
        """Everything loggable about a subject. The text is never part of it."""
        return {
            "language": self.language,
            "intent": self.intent.value,
            "domain": self.domain.value,
            "confidence": round(self.confidence, 4),
            "text_chars": len(self.text),
            "entity_count": len(self.entities),
        }


__all__ = ["LOW_CONFIDENCE_THRESHOLD", "Subject", "SubjectDomain", "SubjectIntent"]

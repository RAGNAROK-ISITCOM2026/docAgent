"""The report structure (the deliverable of structure selection) and the rendered report."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import FieldInvariantError
from .evidence import Provenance
from .ids import RunId
from .subject import SubjectDomain, SubjectIntent


class SectionKind(StrEnum):
    EXECUTIVE_SUMMARY = "executive_summary"
    CONTEXT = "context"
    FINDINGS = "findings"
    COMPARISON = "comparison"
    TIMELINE = "timeline"
    RISKS = "risks"
    OBLIGATIONS = "obligations"
    FIGURES = "figures"
    PROCEDURE = "procedure"
    RECOMMENDATIONS = "recommendations"
    OPEN_QUESTIONS = "open_questions"
    SOURCES = "sources"
    APPENDIX = "appendix"


class SectionStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"


def compute_structure_id(
    template_id: str, section_ids: Sequence[str], adapted: Sequence[str]
) -> str:
    """Stable hash of (template, section ids, adaptations); same inputs always give same id."""
    payload = "\x1f".join(["t", template_id, "s", *section_ids, "a", *adapted])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class SectionSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    section_id: str
    kind: SectionKind
    title_key: str  # i18n key, never a literal title
    required: bool
    min_evidence: int = Field(ge=0)
    max_tokens: int = Field(ge=1)
    # Derived from the user's question, so personal data: never shown in a repr.
    evidence_query: str | None = Field(default=None, repr=False)

    @field_validator("section_id", "title_key")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be non-empty")
        return value

    @field_validator("evidence_query")
    @classmethod
    def _query_present_if_set(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise FieldInvariantError("evidence_query must be absent or non-blank")
        return value


class ReportStructure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    structure_id: str
    template_id: str
    sections: tuple[SectionSpec, ...]
    intent: SubjectIntent
    domain: SubjectDomain
    rationale_key: str  # i18n key naming why this template was chosen
    adapted: tuple[str, ...] = ()

    @field_validator("structure_id", "template_id", "rationale_key")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be non-empty")
        return value

    @field_validator("sections")
    @classmethod
    def _sections_valid(cls, value: tuple[SectionSpec, ...]) -> tuple[SectionSpec, ...]:
        if not value:
            raise ValueError("a report structure needs at least one section")
        ids = [section.section_id for section in value]
        if len(set(ids)) != len(ids):
            raise ValueError("section_id must be unique within a structure")
        return value

    @field_validator("adapted")
    @classmethod
    def _adapted_valid(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("adaptation ids must be non-empty")
        if len(set(value)) != len(value):
            raise ValueError("adaptation ids must be unique")
        return value

    @property
    def section_ids(self) -> tuple[str, ...]:
        return tuple(section.section_id for section in self.sections)

    def section(self, section_id: str) -> SectionSpec | None:
        for spec in self.sections:
            if spec.section_id == section_id:
                return spec
        return None

    def log_fields(self) -> dict[str, object]:
        return {
            "structure_id": self.structure_id,
            "template_id": self.template_id,
            "intent": self.intent.value,
            "domain": self.domain.value,
            "section_count": len(self.sections),
            "rationale_key": self.rationale_key,
            "adapted": list(self.adapted),
        }


class RenderedSection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    spec: SectionSpec
    body: str = Field(repr=False)  # generated prose over document content: personal data
    citations: tuple[Provenance, ...]
    status: SectionStatus

    @model_validator(mode="after")
    def _claims_are_cited(self) -> RenderedSection:
        if self.status is SectionStatus.UNSUPPORTED:
            return self
        if not self.citations:
            raise FieldInvariantError(
                "a supported or partial section must carry at least one citation",
                section_id=self.spec.section_id,
                status=self.status.value,
            )
        if not self.body.strip():
            raise FieldInvariantError(
                "a supported or partial section must have a body",
                section_id=self.spec.section_id,
                status=self.status.value,
            )
        return self

    def __repr__(self) -> str:
        return (
            f"RenderedSection(section_id={self.spec.section_id!r}, "
            f"status={self.status.value!r}, citation_count={len(self.citations)}, "
            f"body_chars={len(self.body)})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def log_fields(self) -> dict[str, object]:
        return {
            "section_id": self.spec.section_id,
            "kind": self.spec.kind.value,
            "status": self.status.value,
            "citation_count": len(self.citations),
            "body_chars": len(self.body),
        }


class Report(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    structure: ReportStructure
    sections: tuple[RenderedSection, ...]
    generated_at: datetime
    run_id: RunId

    @field_validator("run_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("run_id must be non-empty")
        return value

    @model_validator(mode="after")
    def _sections_follow_structure(self) -> Report:
        planned = self.structure.section_ids
        rendered = [section.spec.section_id for section in self.sections]
        if len(set(rendered)) != len(rendered):
            raise FieldInvariantError("a section was rendered twice", run_id=self.run_id)
        unknown = [sid for sid in rendered if sid not in planned]
        if unknown:
            raise FieldInvariantError(
                "rendered section absent from the selected structure",
                run_id=self.run_id,
                unknown_count=len(unknown),
            )
        order = [planned.index(sid) for sid in rendered]
        if order != sorted(order):
            raise FieldInvariantError(
                "rendered sections reordered the structure", run_id=self.run_id
            )
        return self

    @property
    def unsupported_section_ids(self) -> tuple[str, ...]:
        return tuple(
            section.spec.section_id
            for section in self.sections
            if section.status is SectionStatus.UNSUPPORTED
        )

    def log_fields(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "structure_id": self.structure.structure_id,
            "section_count": len(self.sections),
            "unsupported_count": len(self.unsupported_section_ids),
            "citation_count": sum(len(section.citations) for section in self.sections),
        }


__all__ = [
    "RenderedSection",
    "Report",
    "ReportStructure",
    "SectionKind",
    "SectionSpec",
    "SectionStatus",
    "compute_structure_id",
]

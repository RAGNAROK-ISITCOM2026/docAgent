"""The single intermediate export model every renderer consumes, plus its bounds and ACL gate.

A `Report` is the renderer-agnostic result of the run. An `ExportDocument` is that report after
three things have been proven: the caller may export every source it rests on, every claim resolves
to a complete citation, and the whole thing fits inside declared bounds. Renderers receive only
this model, so none of them can reach evidence, ACL or a clock of its own.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Protocol, runtime_checkable

from docagent_shared.context import RequestContext
from docagent_shared.evidence import Provenance
from docagent_shared.ids import DocumentId, TenantId, VersionId
from docagent_shared.ports import LoggerPort
from docagent_shared.report import Report, SectionKind, SectionStatus
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .citations import assert_citation_invariant, citation_key, escape_passage, has_provenance
from .errors import (
    CitationResolutionError,
    ExportBudgetError,
    ExportForbiddenError,
)

# Locales written right to left. Export only needs the script direction, never a full CLDR table.
RTL_LANGUAGES: frozenset[str] = frozenset({"ar", "fa", "he", "ur", "ps", "sd", "yi", "dv"})

DEFAULT_LOCALE = "en"


class ExportFormat(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    JSON = "json"
    CSV = "csv"


class ExportTheme(StrEnum):
    """`ExportTheme` in `openapi/api-v1.yaml` and `settings.theme` in `queues/export.jobs.json`.

    A PDF look, nothing more: no theme relaxes a gate, drops a citation or hides a section.
    Formats other than PDF ignore it. `original` keeps the uploaded PDF's own pages.
    """

    CLASSIQUE = "classique"
    MODERNE = "moderne"
    RAPPORT = "rapport"
    ORIGINAL = "original"


DEFAULT_THEME = ExportTheme.CLASSIQUE


def is_rtl(locale: str) -> bool:
    """Direction of a BCP-47-ish locale tag; unknown tags are left to right."""
    return locale.strip().lower().split("-")[0] in RTL_LANGUAGES


class ExportLimits(BaseModel):
    """Every bound an export is held to. A breach fails the export; nothing is ever trimmed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_sections: int = Field(default=64, ge=1)
    max_citations: int = Field(default=500, ge=1)
    max_body_chars: int = Field(default=200_000, ge=1)
    max_bytes: int = Field(default=5_242_880, ge=1)
    max_pages: int = Field(default=200, ge=1)
    max_line_chars: int = Field(default=95, ge=16)
    timeout_ms: int = Field(default=30_000, ge=1)


class ExportCitation(BaseModel):
    """A citation as a renderer sees it: a marker plus the five fields that make it resolvable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    marker: int = Field(ge=1)
    document_id: DocumentId
    version_id: VersionId
    content_hash: str
    page: int = Field(ge=1)
    block_id: str

    @field_validator("document_id", "version_id", "content_hash", "block_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            # Not a pydantic ValueError: the message must never echo the rejected value.
            raise CitationResolutionError("citation field is empty")
        return value

    @property
    def label(self) -> str:
        return f"[{self.marker}]"

    def reference(self) -> str:
        """Human-checkable, content-free reference line. Ids and numbers only."""
        return (
            f"{self.label} {self.document_id} @ {self.version_id} "
            f"p.{self.page} #{self.block_id} {self.content_hash}"
        )

    def as_source(self) -> dict[str, object]:
        """Contract spelling (`source_hash`, `page_number`) used by the manifest."""
        return {
            "document_id": str(self.document_id),
            "version_id": str(self.version_id),
            "source_hash": self.content_hash,
            "page_number": self.page,
            "block_id": self.block_id,
        }


class ExportSection(BaseModel):
    """One section, flattened and inert: body lines are already escaped passage text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    section_id: str
    kind: SectionKind
    title_key: str
    status: SectionStatus
    required: bool
    # Personal data (document content): never in a repr, never in a log field.
    body_lines: tuple[str, ...] = Field(repr=False)
    citations: tuple[ExportCitation, ...]

    def __repr__(self) -> str:
        return (
            f"ExportSection(section_id={self.section_id!r}, status={self.status.value!r}, "
            f"citation_count={len(self.citations)}, line_count={len(self.body_lines)})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    @property
    def body(self) -> str:
        return "\n".join(self.body_lines)

    def log_fields(self) -> dict[str, object]:
        return {
            "section_id": self.section_id,
            "kind": self.kind.value,
            "status": self.status.value,
            "citation_count": len(self.citations),
            "line_count": len(self.body_lines),
        }


class ExportDocument(BaseModel):
    """What the four renderers render. No ports, no clock, no evidence, no ACL: facts only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: TenantId
    run_id: str
    structure_id: str
    template_id: str
    locale: str = DEFAULT_LOCALE
    include_citations: bool = True
    sections: tuple[ExportSection, ...]
    # Deduplicated union of every section citation, globally ordered; the manifest's `sources`.
    citations: tuple[ExportCitation, ...]

    @field_validator("sections")
    @classmethod
    def _sections_present(cls, value: tuple[ExportSection, ...]) -> tuple[ExportSection, ...]:
        if not value:
            raise CitationResolutionError("an export document needs at least one section")
        return value

    @property
    def rtl(self) -> bool:
        return is_rtl(self.locale)

    @property
    def unsupported_section_ids(self) -> tuple[str, ...]:
        return tuple(
            section.section_id
            for section in self.sections
            if section.status is SectionStatus.UNSUPPORTED
        )

    def log_fields(self) -> dict[str, object]:
        return {
            "tenant_id": self.tenant_id,
            "run_id": self.run_id,
            "structure_id": self.structure_id,
            "template_id": self.template_id,
            "locale": self.locale,
            "section_count": len(self.sections),
            "citation_count": len(self.citations),
            "unsupported_count": len(self.unsupported_section_ids),
            "rtl": self.rtl,
        }


class ExportPermission(BaseModel):
    """One ACL answer about one document version. Absence of an answer is a denial."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: DocumentId
    version_id: VersionId
    allowed: bool = False
    # art. 18/21 restriction. `FROZEN_DOCUMENT_FORBIDDEN` in api/app/policy/permissions.py lists
    # EXPORT_CREATE, so a frozen document refuses export here for exactly the same reason.
    frozen: bool = False


@runtime_checkable
class ExportAclPort(Protocol):
    """The API plane owns the ACL predicate; worker-agent asks it, never re-implements it."""

    def permissions(
        self, *, ctx: RequestContext, sources: Sequence[Provenance]
    ) -> Sequence[ExportPermission]: ...


def _permission_index(
    permissions: Sequence[ExportPermission],
) -> Mapping[tuple[str, str], ExportPermission]:
    return {(str(p.document_id), str(p.version_id)): p for p in permissions}


def assert_export_allowed(
    sources: Sequence[Provenance],
    *,
    ctx: RequestContext,
    acl: ExportAclPort,
    stage: str,
) -> None:
    """Fail closed on every branch: frozen, denied, or simply unanswered all refuse the export."""
    ctx.requires_content_access()
    if not sources:
        raise ExportForbiddenError(
            "an export must name at least one source version",
            stage=stage,
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
        )
    index = _permission_index(acl.permissions(ctx=ctx, sources=tuple(sources)))
    frozen = 0
    denied = 0
    unanswered = 0
    for provenance in sources:
        key = (str(provenance.document_id), str(provenance.version_id))
        permission = index.get(key)
        if permission is None:
            unanswered += 1
        elif permission.frozen:
            frozen += 1
        elif not permission.allowed:
            denied += 1
    if frozen or denied or unanswered:
        raise ExportForbiddenError(
            "export refused for at least one source version",
            stage=stage,
            tenant_id=ctx.tenant_id,
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            source_count=len(sources),
            frozen_count=frozen,
            denied_count=denied,
            unanswered_count=unanswered,
        )


def _citation_from(provenance: Provenance, marker: int) -> ExportCitation:
    if not has_provenance(provenance):
        raise CitationResolutionError(
            "citation does not resolve to a document version, page and block", marker=marker
        )
    return ExportCitation(
        marker=marker,
        document_id=provenance.document_id,
        version_id=provenance.version_id,
        content_hash=provenance.content_hash,
        page=provenance.page,
        block_id=provenance.block_id,
    )


def _escaped_lines(body: str) -> tuple[str, ...]:
    """Make every body line inert, including prose a generator produced outside this folder."""
    lines = [escape_passage(line) for line in body.split("\n")]
    return tuple(line for line in lines if line)


def build_export_document(
    report: Report,
    *,
    ctx: RequestContext,
    acl: ExportAclPort,
    logger: LoggerPort,
    limits: ExportLimits | None = None,
    locale: str = DEFAULT_LOCALE,
    include_citations: bool = True,
) -> ExportDocument:
    """Report -> ExportDocument. ACL before the work and again on the assembled result."""
    bounds = limits or ExportLimits()
    if not include_citations:
        # An export without provenance is not a DocAgent export; there is no flag to turn the
        # product invariant off, so the only honest answer is a refusal.
        raise CitationResolutionError(
            "an export without citations is not permitted", run_id=ctx.run_id
        )

    declared_sources = tuple(
        provenance for section in report.sections for provenance in section.citations
    )
    assert_export_allowed(declared_sources, ctx=ctx, acl=acl, stage="pre")

    if len(report.sections) > bounds.max_sections:
        raise ExportBudgetError(
            "section count exceeds the export bound",
            section_count=len(report.sections),
            max_sections=bounds.max_sections,
        )

    sections: list[ExportSection] = []
    global_order: dict[tuple[str, str, int, str, str], Provenance] = {}
    body_chars = 0
    for rendered in report.sections:
        citations = tuple(
            _citation_from(provenance, marker)
            for marker, provenance in enumerate(rendered.citations, start=1)
        )
        body_lines = _escaped_lines(rendered.body)
        body = "\n".join(body_lines)
        # Escaping must not have destroyed a marker: re-assert, do not hope.
        assert_citation_invariant(
            section_id=rendered.spec.section_id,
            status=rendered.status,
            body=body,
            citations=rendered.citations,
        )
        body_chars += len(body)
        if body_chars > bounds.max_body_chars:
            raise ExportBudgetError(
                "body size exceeds the export bound",
                body_chars=body_chars,
                max_body_chars=bounds.max_body_chars,
            )
        for provenance in rendered.citations:
            global_order.setdefault(citation_key(provenance), provenance)
        sections.append(
            ExportSection(
                section_id=rendered.spec.section_id,
                kind=rendered.spec.kind,
                title_key=rendered.spec.title_key,
                status=rendered.status,
                required=rendered.spec.required,
                body_lines=body_lines,
                citations=citations,
            )
        )

    if len(global_order) > bounds.max_citations:
        raise ExportBudgetError(
            "citation count exceeds the export bound",
            citation_count=len(global_order),
            max_citations=bounds.max_citations,
        )

    global_citations = tuple(
        _citation_from(global_order[key], marker)
        for marker, key in enumerate(sorted(global_order), start=1)
    )
    document = ExportDocument(
        tenant_id=ctx.tenant_id,
        run_id=str(ctx.run_id),
        structure_id=report.structure.structure_id,
        template_id=report.structure.template_id,
        locale=locale,
        include_citations=True,
        sections=tuple(sections),
        citations=global_citations,
    )
    # Post-check on what was actually assembled, not on what the query asked for.
    assert_export_allowed(
        tuple(global_order[key] for key in sorted(global_order)),
        ctx=ctx,
        acl=acl,
        stage="post",
    )
    logger.info("export.document.built", **(ctx.log_fields() | document.log_fields()))
    return document


__all__ = [
    "DEFAULT_LOCALE",
    "DEFAULT_THEME",
    "RTL_LANGUAGES",
    "ExportAclPort",
    "ExportCitation",
    "ExportDocument",
    "ExportFormat",
    "ExportLimits",
    "ExportPermission",
    "ExportSection",
    "ExportTheme",
    "assert_export_allowed",
    "build_export_document",
    "is_rtl",
]

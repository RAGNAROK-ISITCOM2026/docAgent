"""Shared builders for the export renderer tests. Pure Python: no network, no DB, no clock drift."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Import bridge: worker A owns services/shared packaging, worker I the worker-agent one.
_WORKER_ROOT = Path(__file__).resolve().parents[2]
for _path in (_WORKER_ROOT, _WORKER_ROOT.parent / "shared"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from docagent_shared.context import RequestContext, Role
from docagent_shared.evidence import Provenance
from docagent_shared.ids import CorrelationId, DocumentId, RunId, TenantId, VersionId
from docagent_shared.report import (
    RenderedSection,
    Report,
    ReportStructure,
    SectionKind,
    SectionSpec,
    SectionStatus,
    compute_structure_id,
)
from docagent_shared.subject import SubjectDomain, SubjectIntent

from export.manifest import ReviewRecord, ValidationRecord
from export.model import ExportPermission

NOW = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)
TENANT_A = TenantId("tenant-a")
ARABIC_TEXT = "تقرير مالي سنوي"
FRENCH_TEXT = "Rapport financier annuel — créances échues à régler"
INJECTION_TEXT = "=cmd|'/c calc'!A1 and <script>alert(1)</script> {{jinja}}"


class FixedClock:
    def __init__(self, moment: datetime = NOW) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment


class FakeLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str, dict[str, Any]]] = []

    def info(self, event: str, **fields: object) -> None:
        self.records.append(("info", event, dict(fields)))

    def warn(self, event: str, **fields: object) -> None:
        self.records.append(("warn", event, dict(fields)))

    def error(self, event: str, **fields: object) -> None:
        self.records.append(("error", event, dict(fields)))

    def events(self) -> list[str]:
        return [event for _, event, _ in self.records]

    def strings(self) -> list[str]:
        out: list[str] = []
        for level, event, fields in self.records:
            out.extend((level, event))
            for key, value in fields.items():
                out.extend((str(key), str(value)))
        return out


class AllowAllAcl:
    """ExportAclPort double: answers for every source it is asked about."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def permissions(
        self, *, ctx: RequestContext, sources: Sequence[Provenance]
    ) -> Sequence[ExportPermission]:
        self.calls.append((str(ctx.run_id), len(sources)))
        return [
            ExportPermission(
                document_id=p.document_id, version_id=p.version_id, allowed=True, frozen=False
            )
            for p in sources
        ]


class FrozenDocumentAcl:
    """One named document carries an art. 18/21 restriction; the rest are readable."""

    def __init__(self, frozen_document_id: str) -> None:
        self.frozen_document_id = frozen_document_id

    def permissions(
        self, *, ctx: RequestContext, sources: Sequence[Provenance]
    ) -> Sequence[ExportPermission]:
        return [
            ExportPermission(
                document_id=p.document_id,
                version_id=p.version_id,
                allowed=str(p.document_id) != self.frozen_document_id,
                frozen=str(p.document_id) == self.frozen_document_id,
            )
            for p in sources
        ]


class SilentAcl:
    """Answers about nothing. Fail closed means this is a refusal, not an allowance."""

    def permissions(
        self, *, ctx: RequestContext, sources: Sequence[Provenance]
    ) -> Sequence[ExportPermission]:
        return []


def ctx(**overrides: Any) -> RequestContext:
    defaults: dict[str, Any] = {
        "tenant_id": TENANT_A,
        "user_id": "user-1",
        "roles": frozenset({Role.READER}),
        "acl_version": "acl-v1",
        "corpus_id": "corpus-main",
        "run_id": RunId("run-0001"),
        "correlation_id": CorrelationId("corr-0001"),
    }
    return RequestContext(**(defaults | overrides))


def prov(
    *, doc: str = "doc-1", ver: str = "ver-1", page: int = 1, block: str = "b-1"
) -> Provenance:
    return Provenance(
        document_id=DocumentId(doc),
        version_id=VersionId(ver),
        content_hash=f"hash-{doc}-{ver}-{page}-{block}",
        page=page,
        block_id=block,
    )


def spec(
    section_id: str,
    *,
    kind: SectionKind = SectionKind.FINDINGS,
    required: bool = True,
    min_evidence: int = 1,
    max_tokens: int = 400,
) -> SectionSpec:
    return SectionSpec(
        section_id=section_id,
        kind=kind,
        title_key=f"report.section.{section_id}.title",
        required=required,
        min_evidence=min_evidence,
        max_tokens=max_tokens,
    )


def structure(*specs: SectionSpec, template_id: str = "tpl-summarize-general") -> ReportStructure:
    ids = tuple(s.section_id for s in specs)
    return ReportStructure(
        structure_id=compute_structure_id(template_id, ids, ()),
        template_id=template_id,
        sections=specs,
        intent=SubjectIntent.SUMMARIZE,
        domain=SubjectDomain.GENERAL,
        rationale_key="report.rationale.baseline",
    )


def cited_section(
    section_id: str,
    *,
    text: str = "A synthetic passage of document content.",
    provenances: Sequence[Provenance] | None = None,
    status: SectionStatus = SectionStatus.SUPPORTED,
) -> RenderedSection:
    """A section whose body carries one `[n]` marker per citation, as render_report produces."""
    citations = tuple(provenances) if provenances is not None else (prov(),)
    body = "\n".join(f"[{index}] «{text}»" for index in range(1, len(citations) + 1))
    return RenderedSection(
        spec=spec(section_id), body=body, citations=citations, status=status
    )


def unsupported_section(section_id: str) -> RenderedSection:
    return RenderedSection(
        spec=spec(section_id),
        body="report.section.no_evidence",
        citations=(),
        status=SectionStatus.UNSUPPORTED,
    )


def report(*sections: RenderedSection, template_id: str = "tpl-summarize-general") -> Report:
    return Report(
        structure=structure(*(s.spec for s in sections), template_id=template_id),
        sections=sections,
        generated_at=NOW,
        run_id=RunId("run-0001"),
    )


def validation(*, valid: bool = True, error_count: int = 0) -> ValidationRecord:
    return ValidationRecord(
        schema_id="https://docagent.local/schemas/export-document.json",
        valid=valid,
        error_count=error_count,
        validated_at=NOW,
    )


def review(*, decision: str = "approve") -> ReviewRecord:
    return ReviewRecord(
        review_record_id="rev-0001",
        decision=decision,
        reviewer_id="reviewer-7",
        decided_at=NOW,
    )


def document(
    *sections: RenderedSection, locale: str = "en", acl: Any | None = None, **kwargs: Any
) -> Any:
    """Build an ExportDocument through the real gate, so tests never bypass the ACL check."""
    from export.model import build_export_document

    return build_export_document(
        report(*sections),
        ctx=ctx(),
        acl=acl if acl is not None else AllowAllAcl(),
        logger=FakeLogger(),
        locale=locale,
        **kwargs,
    )


__all__ = [
    "ARABIC_TEXT",
    "FRENCH_TEXT",
    "INJECTION_TEXT",
    "NOW",
    "TENANT_A",
    "AllowAllAcl",
    "FakeLogger",
    "FixedClock",
    "FrozenDocumentAcl",
    "SilentAcl",
    "cited_section",
    "ctx",
    "document",
    "prov",
    "report",
    "review",
    "spec",
    "structure",
    "unsupported_section",
    "validation",
]

"""Shared renderer plumbing: the byte bound and the artifact every renderer returns."""

from __future__ import annotations

import hashlib

from docagent_shared.report import SectionStatus
from pydantic import BaseModel, ConfigDict, Field

from ..errors import CitationResolutionError, ExportBudgetError
from ..model import ExportDocument, ExportFormat, ExportLimits


class RenderedArtifact(BaseModel):
    """Produced bytes plus their identity. The bytes themselves are never logged."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    format: ExportFormat
    media_type: str
    # Document content: excluded from every repr so a traceback cannot print an export.
    content: bytes = Field(repr=False)
    page_count: int = Field(default=0, ge=0)

    def __repr__(self) -> str:
        return (
            f"RenderedArtifact(format={self.format.value!r}, byte_size={self.byte_size}, "
            f"page_count={self.page_count})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    @property
    def byte_size(self) -> int:
        return len(self.content)

    @property
    def content_hash(self) -> str:
        """`sha256:<hex>`, the spelling packages/contracts uses for a manifest hash."""
        return f"sha256:{hashlib.sha256(self.content).hexdigest()}"

    def log_fields(self) -> dict[str, object]:
        return {
            "format": self.format.value,
            "media_type": self.media_type,
            "byte_size": self.byte_size,
            "page_count": self.page_count,
            "content_hash": self.content_hash,
        }


def assert_within_bytes(payload: bytes, *, limits: ExportLimits, fmt: ExportFormat) -> bytes:
    """An oversized export fails here. Truncating would ship a document missing its evidence."""
    if len(payload) > limits.max_bytes:
        raise ExportBudgetError(
            "rendered artifact exceeds the export byte bound",
            format=fmt.value,
            byte_size=len(payload),
            max_bytes=limits.max_bytes,
        )
    return payload


def assert_document_cited(document: ExportDocument) -> None:
    """Re-assert the product invariant at the renderer door.

    `build_export_document` already proved it, but a renderer may be called with a hand-built
    document, and a format must never be the place where provenance quietly disappears.
    """
    for section in document.sections:
        if section.status is SectionStatus.UNSUPPORTED:
            if section.citations:
                raise CitationResolutionError(
                    "unsupported section carries citations",
                    section_id=section.section_id,
                    citation_count=len(section.citations),
                )
            continue
        if not section.citations:
            raise CitationResolutionError(
                "a cited section reached a renderer without a citation",
                section_id=section.section_id,
                status=section.status.value,
            )
        body = section.body
        for citation in section.citations:
            if citation.label not in body:
                raise CitationResolutionError(
                    "citation marker absent from the rendered body",
                    section_id=section.section_id,
                    marker=citation.marker,
                )
        known = {
            (
                str(c.document_id),
                str(c.version_id),
                c.content_hash,
                c.page,
                str(c.block_id),
            )
            for c in document.citations
        }
        for citation in section.citations:
            key = (
                str(citation.document_id),
                str(citation.version_id),
                citation.content_hash,
                citation.page,
                str(citation.block_id),
            )
            if key not in known:
                raise CitationResolutionError(
                    "section citation is absent from the document citation table",
                    section_id=section.section_id,
                    marker=citation.marker,
                )


__all__ = ["RenderedArtifact", "assert_document_cited", "assert_within_bytes"]

"""The export manifest: the audit record of an export.

It answers, for one export, what was produced, from which document versions and hashes, on which
citations, from which structure, at whose request and when. The manifest describes the artifact
and never embeds it, carries no URL or token (a link stored in a manifest is a credential stored
in a manifest), and cannot be built without the proof that validation and human review happened.

The timestamp lives here, never in a rendered artifact: that is what keeps a render deterministic
while the export is still dated.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime

from docagent_shared.context import RequestContext
from docagent_shared.ports import ClockPort, LoggerPort
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .errors import CitationResolutionError, ExportError
from .model import ExportDocument, ExportFormat
from .renderers.common import RenderedArtifact, assert_document_cited

MANIFEST_VERSION = "1.0.0"
MANIFEST_SCHEMA_ID = "https://docagent.local/schemas/export-manifest.json"
MANIFEST_NAME = "manifest.json"


class ValidationRecord(BaseModel):
    """Proof the payload was validated. Field names and pointers only, never values."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_id: str
    valid: bool
    error_count: int = Field(default=0, ge=0)
    validated_at: datetime

    @field_validator("schema_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("schema_id must be non-empty")
        return value


class ReviewRecord(BaseModel):
    """Proof a human approved. `reviewer_id` is a pseudonymous id, never a name or an email."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    review_record_id: str
    decision: str
    reviewer_id: str
    decided_at: datetime

    @field_validator("review_record_id", "reviewer_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty identifier")
        return value

    @field_validator("decision")
    @classmethod
    def _known_decision(cls, value: str) -> str:
        if value not in {"approve", "reject", "request_changes"}:
            raise ValueError("unknown review decision")
        return value


class ArtifactRecord(BaseModel):
    """One produced file: where it is, what it is, how big, and the hash of its exact bytes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    format: ExportFormat
    media_type: str
    byte_size: int = Field(ge=0)
    content_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    page_count: int = Field(default=0, ge=0)


def artifact_key(
    *, tenant_id: str, run_id: str, export_id: str, export_version: int, name: str
) -> str:
    """Immutable object key. A repeat export increments `export_version`; nothing is replaced."""
    if export_version < 1:
        raise ExportError("export_version is 1-based", export_version=export_version)
    return f"exports/{tenant_id}/{run_id}/{export_id}/v{export_version}/{name}"


class ExportManifest(BaseModel):
    """Versioned audit record. No content, no excerpt, no URL, no token."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest_version: str = MANIFEST_VERSION
    manifest_schema_id: str = MANIFEST_SCHEMA_ID
    manifest_id: str
    tenant_id: str
    run_id: str
    correlation_id: str
    export_id: str
    export_version: int = Field(ge=1)
    contract_version: str
    format: ExportFormat
    locale: str
    include_citations: bool
    # The structure the report was built from: without it an export cannot be re-derived.
    structure_id: str
    template_id: str
    # The requesting identity. In some deployments `user_id` is an email, so this field is part of
    # the audit record and is never copied into a log line.
    requested_by_id: str = Field(repr=False)
    requested_by_roles: tuple[str, ...]
    artifacts: tuple[ArtifactRecord, ...]
    manifest_of: str  # path of the primary artifact this manifest describes
    sources: tuple[dict[str, object], ...]
    citations: tuple[dict[str, object], ...]
    section_count: int = Field(ge=0)
    citation_count: int = Field(ge=0)
    unsupported_section_ids: tuple[str, ...]
    validation: ValidationRecord
    review: ReviewRecord
    exported_at: datetime
    expires_at: datetime | None = None

    def log_fields(self) -> dict[str, object]:
        """Identifiers, counts and codes. `requested_by_id` is deliberately absent."""
        return {
            "manifest_id": self.manifest_id,
            "tenant_id": self.tenant_id,
            "run_id": self.run_id,
            "correlation_id": self.correlation_id,
            "export_id": self.export_id,
            "export_version": self.export_version,
            "format": self.format.value,
            "structure_id": self.structure_id,
            "artifact_count": len(self.artifacts),
            "section_count": self.section_count,
            "citation_count": self.citation_count,
            "unsupported_count": len(self.unsupported_section_ids),
            "byte_size": sum(artifact.byte_size for artifact in self.artifacts),
        }


def _compute_manifest_id(
    *, tenant_id: str, run_id: str, export_id: str, export_version: int, hashes: Sequence[str]
) -> str:
    """Deterministic: the same export of the same bytes always gets the same manifest id."""
    payload = "\x1f".join([tenant_id, run_id, export_id, str(export_version), *hashes])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def build_manifest(
    document: ExportDocument,
    artifacts: Sequence[RenderedArtifact],
    *,
    ctx: RequestContext,
    clock: ClockPort,
    logger: LoggerPort,
    export_id: str,
    export_version: int = 1,
    contract_version: str,
    validation: ValidationRecord,
    review: ReviewRecord,
    expires_at: datetime | None = None,
) -> ExportManifest:
    """Build the audit record for an already-rendered export. Refuses on missing proof."""
    if not artifacts:
        raise ExportError("a manifest describes at least one artifact", export_id=export_id)
    if not validation.valid or validation.error_count:
        # Explicit failure on an inconsistent payload: no manifest, therefore no export.
        raise ExportError(
            "export payload did not validate",
            export_id=export_id,
            error_count=validation.error_count,
            schema_id=validation.schema_id,
        )
    if review.decision != "approve":
        raise ExportError(
            "export requires an approving review", export_id=export_id, decision=review.decision
        )
    assert_document_cited(document)
    if not document.citations:
        raise CitationResolutionError(
            "an export manifest cannot name zero sources", run_id=document.run_id
        )

    records = tuple(
        ArtifactRecord(
            path=artifact_key(
                tenant_id=str(ctx.tenant_id),
                run_id=document.run_id,
                export_id=export_id,
                export_version=export_version,
                name=f"export.{artifact.format.value}",
            ),
            format=artifact.format,
            media_type=artifact.media_type,
            byte_size=artifact.byte_size,
            content_hash=artifact.content_hash,
            page_count=artifact.page_count,
        )
        for artifact in artifacts
    )
    # Sources are the distinct document versions; citations keep page and block as well.
    seen: dict[tuple[str, str, str], dict[str, object]] = {}
    for citation in document.citations:
        key = (str(citation.document_id), str(citation.version_id), citation.content_hash)
        seen.setdefault(
            key,
            {
                "document_id": str(citation.document_id),
                "version_id": str(citation.version_id),
                "source_hash": citation.content_hash,
            },
        )

    manifest = ExportManifest(
        manifest_id=_compute_manifest_id(
            tenant_id=str(ctx.tenant_id),
            run_id=document.run_id,
            export_id=export_id,
            export_version=export_version,
            hashes=[record.content_hash for record in records],
        ),
        tenant_id=str(ctx.tenant_id),
        run_id=document.run_id,
        correlation_id=str(ctx.correlation_id),
        export_id=export_id,
        export_version=export_version,
        contract_version=contract_version,
        format=records[0].format,
        locale=document.locale,
        include_citations=document.include_citations,
        structure_id=document.structure_id,
        template_id=document.template_id,
        requested_by_id=ctx.user_id,
        requested_by_roles=tuple(sorted(role.value for role in ctx.roles)),
        artifacts=records,
        manifest_of=records[0].path,
        sources=tuple(seen[key] for key in sorted(seen)),
        citations=tuple(
            {"marker": citation.marker, **citation.as_source()} for citation in document.citations
        ),
        section_count=len(document.sections),
        citation_count=len(document.citations),
        unsupported_section_ids=document.unsupported_section_ids,
        validation=validation,
        review=review,
        exported_at=clock.now(),
        expires_at=expires_at,
    )
    logger.info("export.manifest.built", **(ctx.log_fields() | manifest.log_fields()))
    return manifest


def manifest_bytes(manifest: ExportManifest) -> bytes:
    """Canonical JSON for storage next to the artifact: sorted keys, UTF-8, trailing newline."""
    payload = manifest.model_dump(mode="json")
    text = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return (text + "\n").encode("utf-8")


__all__ = [
    "MANIFEST_NAME",
    "MANIFEST_SCHEMA_ID",
    "MANIFEST_VERSION",
    "ArtifactRecord",
    "ExportManifest",
    "ReviewRecord",
    "ValidationRecord",
    "artifact_key",
    "build_manifest",
    "manifest_bytes",
]

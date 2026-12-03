"""`documents`' public interface: accept an upload into quarantine, read metadata, list, versions.

Two rules shape every function here:
  * the ACL is checked **before** the query (which is tenant-scoped in the query itself) and
    **again** on the assembled result;
  * a document the caller may not read is reported as `not_found`. A 403 would confirm that the id
    exists, which across a tenant boundary is itself a leak.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from docagent_shared import RequestContext, Sensitivity

from ..core.logging import StructuredLogger
from ..errors import NotFound
from ..policy import (
    AclRecord,
    Action,
    QuotaPolicy,
    enforce_upload_caps,
    filter_results,
    require_permission,
    require_scoped,
)
from ..policy.acl import evaluate
from ..policy.audit import record as record_decision
from .quarantine import AntivirusVerdict, GateResult, evaluate_gate
from .schemas import Document, DocumentPage, DocumentState, UploadDeclaration
from .validation import UploadCaps, validate_declared_size, validate_media_type
from .versions import VersionRecord, content_hash, newest_first

_log = StructuredLogger()


@dataclass(frozen=True, slots=True)
class DocumentRow:
    """What the repository returns: the authorization facts and the metadata, never the bytes."""

    acl: AclRecord
    metadata: Document


class DocumentRepository(Protocol):
    async def get(self, *, filters: Mapping[str, Any]) -> DocumentRow | None: ...

    async def list(
        self, *, filters: Mapping[str, Any], limit: int, cursor: str | None
    ) -> tuple[Sequence[DocumentRow], str | None]: ...

    async def versions(self, *, filters: Mapping[str, Any]) -> Sequence[VersionRecord]: ...


@dataclass(frozen=True, slots=True)
class AcceptedUpload:
    document_id: str
    version_id: str
    state: DocumentState
    content_hash: str
    sensitivity: Sensitivity
    gate: GateResult

    @property
    def publish_ocr_job(self) -> bool:
        return self.gate.may_publish_ocr_job


async def read_document(
    context: RequestContext, document_id: str, *, repository: DocumentRepository
) -> Document:
    # Role gate first: it reveals nothing about the object, so a role failure is a plain 403.
    require_permission(context, Action.DOCUMENT_READ)

    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "document_id": document_id}, context=context
    )
    row = await repository.get(filters=filters)
    if row is None:
        raise NotFound("document not found", document_id=document_id)

    decision = evaluate(context, row.acl, Action.DOCUMENT_READ)
    record_decision(decision, context, resource_id=document_id)
    if not decision.allow:
        # Deliberately indistinguishable from "does not exist".
        raise NotFound("document not found", document_id=document_id)

    # Re-check on the assembled result: between the first check and now, the row is what we have.
    if not filter_results(context, [row.acl], Action.DOCUMENT_READ):
        raise NotFound("document not found", document_id=document_id)
    return row.metadata


async def list_documents(
    context: RequestContext,
    *,
    repository: DocumentRepository,
    corpus_id: str | None = None,
    state: DocumentState | None = None,
    limit: int = 25,
    cursor: str | None = None,
) -> DocumentPage:
    require_permission(context, Action.DOCUMENT_LIST)

    filters: dict[str, Any] = {"tenant_id": str(context.tenant_id)}
    if corpus_id:
        filters["corpus_id"] = corpus_id
    if state:
        filters["state"] = state.value
    rows, next_cursor = await repository.list(
        filters=require_scoped(filters, context=context),
        limit=min(max(limit, 1), 100),
        cursor=cursor,
    )

    kept_acl = filter_results(context, [row.acl for row in rows], Action.DOCUMENT_LIST)
    kept_ids = {record.resource_id for record in kept_acl}
    items = tuple(row.metadata for row in rows if row.acl.resource_id in kept_ids)
    _log.info("documents.listed", result_count=len(items), dropped_count=len(rows) - len(items))
    return DocumentPage(items=items, next_cursor=next_cursor)


async def list_versions(
    context: RequestContext, document_id: str, *, repository: DocumentRepository
) -> tuple[VersionRecord, ...]:
    # Reading versions is reading the document: the same 404-not-403 rule applies.
    await read_document(context, document_id, repository=repository)
    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "document_id": document_id}, context=context
    )
    return tuple(newest_first(list(await repository.versions(filters=filters))))


def accept_upload(
    context: RequestContext,
    declaration: UploadDeclaration,
    *,
    head: bytes,
    data: bytes,
    quota_policy: QuotaPolicy,
    verdict: AntivirusVerdict | str | None,
    legal_basis_present: bool,
    document_id: str,
    version_id: str,
    now: datetime,
) -> AcceptedUpload:
    """Validate, cap, hash and gate. Returns the quarantine outcome; it never releases a document
    on its own, and it never raises on a missing verdict — the document simply stays quarantined."""
    require_permission(context, Action.DOCUMENT_UPLOAD)

    caps = UploadCaps(max_bytes=quota_policy.max_file_bytes, max_pages=quota_policy.max_pages)
    validate_declared_size(declaration.declared_byte_count, len(data), caps)
    validate_media_type(declaration.declared_media_type, head)
    enforce_upload_caps(
        quota_policy, byte_count=len(data), page_count=declaration.declared_page_count
    )

    gate = evaluate_gate(
        verdict=verdict,
        legal_basis_present=legal_basis_present,
        declared_sensitivity=declaration.sensitivity,
    )
    digest = content_hash(data)

    _log.info(
        "document.upload.gated",
        document_id=document_id,
        version_id=version_id,
        state=gate.state.value,
        reason_code=gate.reason.value,
        sensitivity=gate.sensitivity.value,
        byte_count=len(data),
        page_count=declaration.declared_page_count,
    )
    if gate.operational_alert:
        # The platform is degraded; the document is safe where it is.
        _log.error("document.quarantined.scanner_unavailable", document_id=document_id)

    return AcceptedUpload(
        document_id=document_id,
        version_id=version_id,
        state=gate.state,
        content_hash=digest,
        sensitivity=gate.sensitivity,
        gate=gate,
    )


__all__ = [
    "AcceptedUpload",
    "DocumentRepository",
    "DocumentRow",
    "accept_upload",
    "list_documents",
    "list_versions",
    "read_document",
]

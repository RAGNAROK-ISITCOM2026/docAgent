"""`/api/v1/documents` routes. Thin by design: validate, delegate to `service`, return a model.

The ACL ordering, the caps and the quarantine rule all live in the plain-Python modules; nothing
security-relevant is decided in this file, so a framework change cannot change a decision.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from docagent_shared import Sensitivity
from fastapi import APIRouter, Depends, File, Form, Path, Query, UploadFile, status

from ..core.deps import ContextDep, QuotaDep, get_document_repository
from ..errors import PayloadTooLarge, ValidationFailed
from ..policy import Action, require_permission
from . import service
from .quarantine import AntivirusVerdict
from .schemas import (
    Document,
    DocumentAccepted,
    DocumentPage,
    DocumentState,
    DocumentVersion,
    UploadDeclaration,
)
from .validation import SNIFF_LENGTH

router = APIRouter(tags=["documents"])

# The request body is read in bounded chunks: a streamed upload must not become API memory.
_CHUNK_BYTES = 256 * 1024


@router.post(
    "/documents",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentAccepted,
    summary="Accept an upload into quarantine",
)
async def create_document(
    context: ContextDep,
    quota_policy: QuotaDep,
    file: Annotated[UploadFile, File()],
    corpus_id: Annotated[str, Form(max_length=64)],
    sensitivity: Annotated[str | None, Form()] = None,
    legal_basis_ref: Annotated[str | None, Form(max_length=64)] = None,
) -> DocumentAccepted:
    require_permission(context, Action.DOCUMENT_UPLOAD)
    data = await _read_capped(file, quota_policy.max_file_bytes)

    declaration = UploadDeclaration(
        corpus_id=corpus_id,
        declared_media_type=file.content_type or "application/octet-stream",
        declared_byte_count=len(data),
        # Unknown or absent resolves to Sensitive here and again in the gate.
        sensitivity=Sensitivity.resolve(sensitivity),
        legal_basis_ref=legal_basis_ref,
    )
    document_id = f"doc-{uuid.uuid4().hex}"
    accepted = service.accept_upload(
        context,
        declaration,
        head=data[:SNIFF_LENGTH],
        data=data,
        quota_policy=quota_policy,
        # The scan has not run yet, so there is no verdict: the document is quarantined and a
        # scan job is what releases it later. This route never releases anything itself.
        verdict=AntivirusVerdict.PENDING,
        legal_basis_present=bool(legal_basis_ref),
        document_id=document_id,
        version_id=f"v-{uuid.uuid4().hex}",
        now=datetime.now(UTC),
    )
    return DocumentAccepted(
        document_id=accepted.document_id,
        version_id=accepted.version_id,
        state=accepted.state,
        job_id=f"job-{uuid.uuid4().hex}",
    )


@router.get("/documents", response_model=DocumentPage, summary="List readable documents")
async def list_documents(
    context: ContextDep,
    repository: Annotated[object, Depends(get_document_repository)],
    corpus_id: Annotated[str | None, Query(max_length=64)] = None,
    state: Annotated[DocumentState | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> DocumentPage:
    return await service.list_documents(
        context,
        repository=repository,  # type: ignore[arg-type]
        corpus_id=corpus_id,
        state=state,
        limit=limit,
        cursor=cursor,
    )


@router.get(
    "/documents/{document_id}",
    response_model=Document,
    summary="Read one document's metadata",
    responses={
        404: {"description": "Unknown, or not readable by this caller - deliberately the same"}
    },
)
async def read_document(
    context: ContextDep,
    document_id: Annotated[str, Path(max_length=64)],
    repository: Annotated[object, Depends(get_document_repository)],
) -> Document:
    # `service.read_document` raises `not_found` for a document the caller may not read: a 403
    # would confirm the id exists, which across a tenant boundary is the leak itself.
    return await service.read_document(context, document_id, repository=repository)  # type: ignore[arg-type]


@router.get(
    "/documents/{document_id}/versions",
    response_model=list[DocumentVersion],
    summary="List versions, newest first",
)
async def list_versions(
    context: ContextDep,
    document_id: str,
    repository: Annotated[object, Depends(get_document_repository)],
) -> list[DocumentVersion]:
    versions = await service.list_versions(context, document_id, repository=repository)  # type: ignore[arg-type]
    return [
        DocumentVersion(
            version_id=version.version_id,
            content_hash=version.content_hash,
            created_at=version.created_at,
        )
        for version in versions
    ]


async def _read_capped(file: UploadFile, max_bytes: int) -> bytes:
    """Stop at the cap instead of buffering an unbounded body on an 8 GB host."""
    buffer = bytearray()
    while chunk := await file.read(_CHUNK_BYTES):
        buffer.extend(chunk)
        if len(buffer) > max_bytes:
            raise PayloadTooLarge("file exceeds the configured size cap", limit=max_bytes)
    if not buffer:
        raise ValidationFailed("empty upload", field="file")
    return bytes(buffer)

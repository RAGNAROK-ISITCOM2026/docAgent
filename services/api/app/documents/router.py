"""`/api/v1/documents` routes. Thin by design: validate, delegate to `service`, return a model.

The ACL ordering, the caps and the quarantine rule all live in the plain-Python modules; nothing
security-relevant is decided in this file, so a framework change cannot change a decision.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from typing import Annotated

from docagent_shared import Sensitivity
from fastapi import APIRouter, Depends, File, Form, Header, Path, Query, UploadFile, status

from ..core.context import with_corpus
from ..core.deps import (
    ContextDep,
    QuotaDep,
    SettingsDep,
    get_corpus_document_types,
    get_document_repository,
    get_idempotency_store,
    get_job_repository,
    get_legal_basis_registry,
    get_publisher,
    get_queue_depth,
    get_rights_repository,
    get_scanner,
    get_usage_counter,
)
from ..core.logging import StructuredLogger
from docagent_shared import CorpusBlockedError

from ..errors import PayloadTooLarge, ValidationFailed
from ..jobs import service as jobs
from ..jobs.idempotency import remember, replay_or_reserve
from ..jobs.routing import JobKind
from ..policy import Action, QuotaKind, consume_usage_quota, require_permission
from ..privacy.legal_basis import Purpose, resolve_document_type
from ..privacy.service import assert_upload_allowed
from . import service
from .antivirus import scan_upload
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
_log = StructuredLogger()

# The request body is read in bounded chunks: a streamed upload must not become API memory.
_CHUNK_BYTES = 256 * 1024
_UPLOAD_ROUTE = "POST /documents"
# The purpose an upload is admitted under. A constant, not a request field: the
# purpose decides what may later be done with the document, so letting the uploader
# name it would let the constrained party choose its own constraint. `resolve_basis`
# checks this same value against the entry's `purposes`, so an entry that does not
# cover it blocks the corpus.
_UPLOAD_PURPOSE = Purpose.ANALYSIS


@router.post(
    "/documents",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentAccepted,
    summary="Accept an upload into quarantine",
)
async def create_document(
    context: ContextDep,
    quota_policy: QuotaDep,
    settings: SettingsDep,
    file: Annotated[UploadFile, File()],
    corpus_id: Annotated[str, Form(max_length=64)],
    repository: Annotated[object, Depends(get_document_repository)],
    job_repository: Annotated[object, Depends(get_job_repository)],
    publisher: Annotated[object, Depends(get_publisher)],
    store: Annotated[object, Depends(get_idempotency_store)],
    queue_depth: Annotated[int, Depends(get_queue_depth)],
    scanner: Annotated[object, Depends(get_scanner)],
    counter: Annotated[object, Depends(get_usage_counter)],
    legal_basis: Annotated[object, Depends(get_legal_basis_registry)],
    corpus_types: Annotated[object, Depends(get_corpus_document_types)],
    sensitivity: Annotated[str | None, Form()] = None,
    legal_basis_ref: Annotated[str | None, Form(max_length=64)] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> DocumentAccepted:
    """Scan, gate, persist, enqueue — and return the job id that actually exists.

    The order is the whole point and it is not negotiable:

      role -> bounded read -> antivirus -> quarantine gate -> document row -> job row -> publish

    The antivirus runs *before* the gate because the gate's input is the verdict, and the gate
    runs before anything is stored because a document must never be recorded in a state no
    scanner authorised. The job row is written before the publish so a broker failure leaves a
    visible job instead of a lost one, and the publish happens only when the gate released the
    document: a quarantined document's OCR job stays in PostgreSQL, unpublished.
    """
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
    # The ACL predicate scopes a document to one corpus, so the record and the request must agree
    # on which one. The declared corpus binds the context for the rest of this request only; it
    # grants nothing, because the grant is still the explicit principal entry built below.
    context = with_corpus(context, declaration.corpus_id)

    document_id = f"doc-{uuid.uuid4().hex}"
    version_id = f"v-{uuid.uuid4().hex}"
    object_ref = service.upload_object_key(context, document_id=document_id, version_id=version_id)

    # A retried upload must not produce a second document and a second OCR job. The key is
    # optional today because the contract does not yet require it on this route; without one the
    # retry is not protected, and that is recorded rather than hidden.
    replay_payload = {
        "corpus_id": declaration.corpus_id,
        "byte_count": len(data),
        "media_type": declaration.declared_media_type,
    }
    if idempotency_key:
        replayed = await replay_or_reserve(
            context,
            route=_UPLOAD_ROUTE,
            client_key=idempotency_key,
            payload=replay_payload,
            store=store,  # type: ignore[arg-type]
        )
        if replayed is not None:
            return DocumentAccepted.model_validate_json(replayed.response_json)
    else:
        _log.warn("document.upload.not_idempotent", reason_code="no_idempotency_key")

    # Fail closed: no scanner, a slow scanner or an unreadable answer all yield UNAVAILABLE,
    # which the gate turns into quarantine plus an operational alert.
    verdict = await scan_upload(
        scanner,
        data=data,
        object_key=object_ref,
        timeout_seconds=settings.antivirus_timeout_seconds,
    )

    now = datetime.now(UTC)
    # The answer now comes from the register, not from the client. `bool(legal_basis_ref)` meant
    # a caller established their own legal basis by sending any string; `legal_basis_present`
    # checks that the tenant has a registered, active, purpose-covering basis for this document
    # type. The type itself is resolved server-side from the corpus — a GDPR control must not take
    # its input from the party it constrains — and an unmapped corpus raises `corpus_blocked`.
    document_type = await resolve_document_type(
        corpus_types,  # type: ignore[arg-type]
        tenant_id=str(context.tenant_id),
        corpus_id=declaration.corpus_id,
    )
    # The ENTRY, not just the boolean. `legal_basis_present` answers yes/no and discards what
    # it resolved, so `documents.legal_basis` and `documents.purpose` were written NULL on every
    # upload - and `documents.is_processable` is generated as clean-scan AND legal_basis AND
    # purpose AND not erased, so a document would have stayed unprocessable even after a clean
    # antivirus verdict. Recording which basis an upload passed under is also the first question
    # an auditor asks.
    #
    # The block path is unchanged: `assert_upload_allowed` raises `CorpusBlockedError`, which is
    # caught here into `entry = None` so the QUARANTINE GATE still turns it into a typed
    # NO_LEGAL_BASIS state rather than a 4xx. That is the whole reason the boolean form existed,
    # and it is preserved - only the resolved value is no longer thrown away.
    try:
        entry = await assert_upload_allowed(
            legal_basis,  # type: ignore[arg-type]
            tenant_id=str(context.tenant_id),
            document_type=document_type,
            basis_ref=legal_basis_ref,
            now=now,
        )
    except CorpusBlockedError:
        entry = None
    basis_present = entry is not None
    accepted = service.accept_upload(
        context,
        declaration,
        head=data[:SNIFF_LENGTH],
        data=data,
        quota_policy=quota_policy,
        verdict=verdict,
        legal_basis_present=basis_present,
        document_id=document_id,
        version_id=version_id,
        now=now,
    )
    # Metered after validation and the gate, before anything is stored. Either order loses
    # something: before validation, a rejected file would spend the tenant's daily allowance;
    # after the write, a refusal would leave a document row with no job behind it.
    # `consume_usage_quota` reserves atomically and raises `quota_exceeded` itself.
    quota = await consume_usage_quota(
        context,
        QuotaKind.DOCUMENTS_PER_DAY,
        policy=quota_policy,
        counter=counter,  # type: ignore[arg-type]
        now_epoch_seconds=int(time.time()),
    )
    await service.store_upload(
        context,
        accepted,
        declaration=declaration,
        repository=repository,  # type: ignore[arg-type]
        now=now,
        # None when the gate blocked, which leaves both columns NULL - the honest record of a
        # document held with no basis.
        legal_basis=entry.basis.value if entry is not None else None,
        purpose=_UPLOAD_PURPOSE.value if entry is not None else None,
    )
    record = await jobs.create_job(
        context,
        kind=JobKind.OCR,
        job_id=f"job-{uuid.uuid4().hex}",
        run_id=None,
        # References only. The bytes stay in object storage and the name the browser sent is
        # never carried: `core.broker.guard_payload` refuses anything that is not in this shape.
        references={
            "document_id": accepted.document_id,
            "version_id": accepted.version_id,
            "corpus_id": declaration.corpus_id,
            "object_ref": object_ref,
            "page_count": declaration.declared_page_count,
        },
        policy=quota_policy,
        used=quota.used,
        queue_depth=queue_depth,
        backpressure_threshold=settings.queue_backpressure_threshold,
        repository=job_repository,  # type: ignore[arg-type]
        publisher=publisher,  # type: ignore[arg-type]
        now=now,
        # The gate decides, not this route: `may_publish_ocr_job` is True only for a released,
        # accepted document. Anything else is recorded and held.
        publish=accepted.publish_ocr_job,
        hold_reason_code=accepted.gate.reason.value,
    )

    response = DocumentAccepted(
        document_id=accepted.document_id,
        version_id=accepted.version_id,
        state=accepted.state,
        job_id=record.job_id,
    )
    if idempotency_key:
        await remember(
            context,
            route=_UPLOAD_ROUTE,
            client_key=idempotency_key,
            payload=replay_payload,
            response_json=response.model_dump_json(),
            status_code=status.HTTP_202_ACCEPTED,
            now=now,
            store=store,  # type: ignore[arg-type]
        )
    return response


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
    rights_repository: Annotated[object, Depends(get_rights_repository)],
) -> Document:
    # `service.read_document` raises `not_found` for a document the caller may not read: a 403
    # would confirm the id exists, which across a tenant boundary is the leak itself. The rights
    # repository is what makes an open erasure or restriction request block the read.
    return await service.read_document(
        context,
        document_id,
        repository=repository,  # type: ignore[arg-type]
        rights_repository=rights_repository,
        # Metadata only, and the same payload `GET /documents` already returns under this
        # action; see `service.read_document`'s docstring for why the stricter default does not
        # apply here, and what still refuses a quarantined document.
        action=Action.DOCUMENT_LIST,
    )


@router.get(
    "/documents/{document_id}/versions",
    response_model=list[DocumentVersion],
    summary="List versions, newest first",
)
async def list_versions(
    context: ContextDep,
    document_id: str,
    repository: Annotated[object, Depends(get_document_repository)],
    rights_repository: Annotated[object, Depends(get_rights_repository)],
) -> list[DocumentVersion]:
    versions = await service.list_versions(
        context,
        document_id,
        repository=repository,  # type: ignore[arg-type]
        rights_repository=rights_repository,
    )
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

"""`/api/v1/documents` routes. Thin by design: validate, delegate to `service`, return a model.

The ACL ordering, the caps and the quarantine rule all live in the plain-Python modules; nothing
security-relevant is decided in this file, so a framework change cannot change a decision.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any

from docagent_shared import CorpusBlockedError, Sensitivity
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)

from ..core.context import with_corpus
from ..core.deps import (
    ContextDep,
    QuotaDep,
    SettingsDep,
    get_adapter,
    get_corpus_document_types,
    get_document_repository,
    get_idempotency_store,
    get_job_repository,
    get_legal_basis_registry,
    get_publisher,
    get_quarantine_writer,
    get_queue_depth,
    get_rights_repository,
    get_run_repository,
    get_scanner,
    get_usage_counter,
)
from ..core.logging import StructuredLogger
from ..errors import NotFound, PayloadTooLarge, StorageUnavailable, ValidationFailed
from ..jobs import service as jobs
from ..jobs.idempotency import remember, replay_or_reserve
from ..jobs.routing import JobKind
from ..jobs.schemas import Analysis, RunState
from ..policy import Action, QuotaKind, consume_usage_quota, require_permission
from ..policy.tenant import require_scoped
from ..privacy.legal_basis import Purpose, resolve_document_type
from ..privacy.service import assert_upload_allowed
from . import service
from .antivirus import scan_upload
from .objectstore import store_original_or_refuse
from .original import read_original_pdf
from .schemas import (
    BlockBox,
    Document,
    DocumentAccepted,
    DocumentPage,
    DocumentState,
    DocumentText,
    DocumentTextBlock,
    DocumentTextPage,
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
    writer: Annotated[object, Depends(get_quarantine_writer)],
    runs: Annotated[object, Depends(get_run_repository)],
    counter: Annotated[object, Depends(get_usage_counter)],
    legal_basis: Annotated[object, Depends(get_legal_basis_registry)],
    corpus_types: Annotated[object, Depends(get_corpus_document_types)],
    sensitivity: Annotated[str | None, Form()] = None,
    legal_basis_ref: Annotated[str | None, Form(max_length=64)] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> DocumentAccepted:
    """Scan, gate, persist, enqueue — and return the job id that actually exists.

    The order is the whole point and it is not negotiable:

      role -> bounded read -> antivirus -> quarantine gate -> BYTES -> document row -> job row
      -> publish

    The antivirus runs *before* the gate because the gate's input is the verdict, and the gate
    runs before anything is stored because a document must never be recorded in a state no
    scanner authorised. The **bytes go to object storage before the row**, because a row whose
    object was never written is a document every downstream reader trusts and nothing can
    satisfy — that step was missing, and it is why each published OCR job failed on an object
    that did not exist. The job row is written before the publish so a broker failure leaves a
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
    # A deposit's extraction IS a run, and giving it one is what makes the pipeline observable.
    # Until now this route passed `run_id=None`: the OCR worker echoed null back, `report_ocr`
    # had no stream to publish to, and `agui_event_journal` stayed empty for every document ever
    # deposited. The progress panel said "Aucun événement reçu" and was telling the truth.
    #
    # The run is the OCR worker's, not an agent's -- `worker_kind` says so -- so this does not
    # pretend an agent ran. It makes the work that DOES happen visible while it happens.
    run_id = f"run-{uuid.uuid4().hex}"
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
    # The bytes, before the row. This is the step that did not exist: the route recorded a
    # document and published an OCR job while the gateway held nothing, so every job failed
    # reading an object that was never written. Ordered here on the same reasoning the quota
    # comment above gives -- after validation and the gate, before anything claims a state --
    # and it refuses rather than degrades, so a storage outage leaves no row behind.
    #
    # The quarantine bucket, whatever the verdict: that is what the bucket is for. The gate still
    # decides whether the OCR job is published, so a held document is stored and unprocessed.
    await store_original_or_refuse(
        writer,
        object_ref=object_ref,
        data=data,
        tenant_id=str(context.tenant_id),
        # The checked facts, not the client's claims: `accept_upload` validated the media type
        # against the magic bytes, and an absent or unknown sensitivity already resolved to
        # Sensitive. The worker re-sniffs the bytes and compares, so writing the type the API
        # verified is what makes its second check mean something.
        media_type=declaration.declared_media_type,
        sensitivity=accepted.sensitivity.value,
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
        run_id=run_id,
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

    # The run row, after the job (runs_job_fk). `worker_kind='worker_ocr'` is the honest label:
    # this run is the extraction, not an agent execution.
    insert_run = getattr(runs, "insert", None)
    if callable(insert_run):
        await insert_run(
            tenant_id=str(context.tenant_id),
            run_id=run_id,
            job_id=record.job_id,
            attempt=record.attempt,
            state=RunState.ACCEPTED,
            worker_kind="worker_ocr",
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


@router.get(
    "/documents/{document_id}/versions/{version_id}/text",
    response_model=DocumentText,
    summary="Extracted text of one version, from its stored Document IR",
)
async def read_version_text(
    context: ContextDep,
    document_id: str,
    version_id: str,
    repository: Annotated[object, Depends(get_document_repository)],
    rights_repository: Annotated[object, Depends(get_rights_repository)],
    reader: Annotated[object, Depends(get_quarantine_writer)],
) -> DocumentText:
    """Serve what the OCR worker extracted, so the reader can show the document.

    This route did not exist, and its absence was the whole reason a document could reach
    `ready` -- bytes stored, IR written, version promoted -- and the interface still said
    "Rien d'extrait pour l'instant". Everything downstream of extraction was invisible for the
    same reason: there was no way to read the text back out.

    The projection is deliberately narrow (see `DocumentTextPage`), and the text it carries is
    **untrusted data**: `apps/web` renders it through `DocumentText`, which isolates direction
    and strips bidi overrides. Nothing here is logged -- the log line below counts pages.
    """
    if reader is None:
        # Same refusal as the write side, for the same reason: no storage, no honest answer.
        raise StorageUnavailable("object storage is not configured")
    version, payload = await service.read_document_text(
        context,
        document_id,
        version_id,
        repository=repository,  # type: ignore[arg-type]
        reader=reader,
        rights_repository=rights_repository,
    )
    pages = tuple(_text_page(page) for page in _as_sequence(payload.get("pages")))
    _log.info(
        "document.text.read",
        document_id=document_id,
        version_id=version.version_id,
        page_count=len(pages),
    )
    return DocumentText(
        document_id=document_id,
        version_id=version.version_id,
        # Non-null by construction: `read_document_text` refuses a version with no IR, and
        # `record_ocr` writes the ref and the digest together.
        ir_sha256=version.ir_sha256 or "",
        page_count=len(pages),
        pages=pages,
    )


@router.get(
    "/documents/{document_id}/versions/{version_id}/original",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
    summary="The original uploaded PDF of one version, for in-app viewing",
)
async def read_version_original(
    context: ContextDep,
    document_id: str,
    version_id: Annotated[str, Path(max_length=64)],
    quota_policy: QuotaDep,
    repository: Annotated[object, Depends(get_document_repository)],
    rights_repository: Annotated[object, Depends(get_rights_repository)],
    reader: Annotated[object, Depends(get_quarantine_writer)],
) -> Response:
    """The PDF the viewer draws the extracted blocks over. Gates and order: `original.py`.

    The viewer `fetch()`es these bytes and renders them itself, so the response is built to NOT
    render when the URL is opened directly: `attachment` with no filename (the API stores none),
    and `Content-Security-Policy: sandbox; default-src 'none'`, so the browser's native PDF viewer
    never runs the file as a document on our origin. `no-store` keeps no cached copy; `nosniff`
    keeps the bytes the PDF they were checked to be.
    """
    if reader is None:
        raise StorageUnavailable("object storage is not configured")
    content = await read_original_pdf(
        context,
        document_id,
        version_id,
        repository=repository,
        rights_repository=rights_repository,
        reader=reader,
        max_bytes=quota_policy.max_file_bytes,
    )
    _log.info(
        "document.original.read",
        document_id=document_id,
        version_id=version_id,
        byte_count=len(content),
    )
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": "attachment",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/documents/{document_id}/analysis",
    response_model=Analysis,
    summary="The Analyzer's claims for this document's most recent analysed run",
)
async def read_document_analysis(
    request: Request,
    context: ContextDep,
    document_id: str,
    repository: Annotated[object, Depends(get_document_repository)],
    rights_repository: Annotated[object, Depends(get_rights_repository)],
) -> Analysis:
    """The Analysis Center's data, resolved from the document rather than from a named run.

    This route did not exist, and `/analysis/{documentId}` said so rather than inventing
    claims -- which was the right call and is why the surface was already built against the
    published schema. The run is resolved server-side because no endpoint links a document to
    its latest run; a client guessing one would present the guess as the document's state.

    The ACL ordering is the rule, not a preference: permission -> ACL'd document read -> stored
    analysis -> **re-check every citation**. The last step is what this surface owes on top of
    the run-scoped sibling: an analysis reached through a document must not return a claim
    citing a different one, whatever the join produced.
    """
    require_permission(context, Action.ANALYSIS_READ)
    # The gate. A quarantined document, another tenant's, or one that does not exist are all
    # `not_found` here, before any claim is read.
    await service.read_document(
        context,
        document_id,
        repository=repository,  # type: ignore[arg-type]
        rights_repository=rights_repository,
    )
    store = get_adapter(request, "analysis_repository")
    stored = await store.get(
        filters=require_scoped(
            {"tenant_id": str(context.tenant_id), "document_id": document_id}, context=context
        )
    )
    if stored is None:
        # Honest, and distinct from "the route does not exist": nothing has analysed this yet.
        raise NotFound("no analysis for this document", document_id=document_id)
    analysis = stored if isinstance(stored, Analysis) else Analysis.model_validate(stored)

    for claim in analysis.claims:
        if any(citation.document_id != document_id for citation in claim.citations):
            _log.error(
                "documents.analysis.citation_outside_document",
                document_id=document_id,
                claim_id=claim.claim_id,
                reason_code="citation_not_authorised",
            )
            raise NotFound("no analysis for this document", document_id=document_id)
    _log.info("documents.analysis.read", document_id=document_id, result_count=len(analysis.claims))
    return analysis


def _as_sequence(value: object) -> list[Any]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text_page(page: Mapping[str, Any]) -> DocumentTextPage:
    """One IR page -> the reader's projection. Unknown shapes are dropped, never guessed."""
    blocks = tuple(
        DocumentTextBlock(
            block_id=str(block.get("block_id") or ""),
            text=str(block.get("text") or ""),
            language=_short(block.get("language"), 16),
            kind=_short(block.get("kind"), 32),
            reading_index=block.get("reading_index")
            if isinstance(block.get("reading_index"), int)
            else None,
            confidence=_fraction(block.get("confidence")),
            bbox=_block_box(block.get("bbox"), page),
        )
        for block in _as_sequence(page.get("blocks"))
        if str(block.get("block_id") or "") and str(block.get("text") or "")
    )
    number = page.get("page_number")
    return DocumentTextPage(
        page_number=number if isinstance(number, int) and number >= 1 else 1,
        language=_short(page.get("language"), 16),
        source=_short(page.get("source"), 32),
        needs_review=bool(page.get("needs_review")),
        blocks=blocks,
    )


def _fraction(value: object) -> float | None:
    """A number in [0, 1], or None. A bool is not a number here, and NaN fails both bounds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0.0 <= value <= 1.0 else None


def _block_box(value: object, page: Mapping[str, Any]) -> BlockBox | None:
    """The stored box as page fractions, or None. Malformed boxes are dropped, never a 500.

    The contract is fractions (`document-ir.json#/$defs/bbox`), and the native and ONNX paths
    write fractions. The Tesseract path writes render PIXELS with the render size as the page
    `width`/`height` (`worker_ocr/engine.py:parse_tesseract_tsv`), so a box with any coordinate
    above 1 is divided by that page size; if the page reports none, the box is dropped.
    """
    if not isinstance(value, Mapping):
        return None
    coords = [value.get(key) for key in ("x0", "y0", "x1", "y1")]
    if not all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in coords):
        return None
    x0, y0, x1, y1 = (float(c) for c in coords)  # type: ignore[arg-type]
    if max(x0, y0, x1, y1) > 1.0:
        width, height = page.get("width"), page.get("height")
        if not all(
            isinstance(d, (int, float)) and not isinstance(d, bool) and d > 0
            for d in (width, height)
        ):
            return None
        x0, x1 = x0 / float(width), x1 / float(width)  # type: ignore[arg-type]
        y0, y1 = y0 / float(height), y1 / float(height)  # type: ignore[arg-type]
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        return None
    return BlockBox(x0=x0, y0=y0, x1=x1, y1=y1)


def _short(value: object, limit: int) -> str | None:
    """A bounded tag, or None. Language and kind are vocabulary, not free text."""
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:limit]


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

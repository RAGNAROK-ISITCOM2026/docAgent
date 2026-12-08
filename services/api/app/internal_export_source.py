"""`GET /internal/v1/exports/{export_id}/source`: the run's original PDF, for the `original` theme.

The export worker holds no object-store credential (`worker-agent/export/adapters.py`), so it
cannot read the upload it is asked to annotate. This route reads it for the worker, **as the
requester**, under exactly the rules the other export routes apply
(`internal_exports.read_export_result`):

    export worker allowlist -> tenant-scoped export row -> row `running` and leased to THIS
      service -> approved review -> requester context -> run's document -> ACL (document:read and
      export:create, which carry quarantine, art. 18 freeze and open erasure) BEFORE
      -> readable state -> not Sensitive -> cited version -> object read (digest-verified, capped)
      -> PDF magic -> ACL AGAIN

Every refusal is closed and typed, and none of them is retryable except a storage outage:

| answer | why |
| --- | --- |
| 404 `not_found` | unknown export, other tenant, no readable document, or the requester's ACL (role, grant, freeze, erasure, quarantine) denies — never a 403, which would confirm the document exists |
| 409 `conflict`, `export_not_leased` | the export is not `running` under a lease held by the calling service |
| 409 `review_required` | the run's review is not `approve` (re-read now, as for the result) |
| 409 `conflict`, `source_*` | `source_sensitive`, `source_not_pdf`, `source_not_readable`, `source_too_large`, `source_ambiguous` |
| 503 `storage_unavailable` | object storage unreachable or the bytes fail their digest |

**Why Sensitive is refused outright.** The project rule for Sensitive documents is minimal excerpts
only; the `original` theme ships the whole file. An unknown sensitivity resolves to Sensitive
(`Sensitivity.resolve`), so it is refused too. The worker names `classique` as the alternative.

The 200 body is the PDF itself, `Cache-Control: no-store`, with three identifier headers the worker
needs: `X-Document-Id`, `X-Version-Id`, `X-Content-Sha256`. The bytes are document content: they
are never logged, and neither is a filename (the API never stores one).
"""

from __future__ import annotations

from typing import Annotated, Any, Final

from docagent_shared import AuthorizationError, RequestContext, Sensitivity
from fastapi import APIRouter, Path, Request, Response

from .core.deps import get_adapter, get_quarantine_writer
from .core.logging import StructuredLogger
from .core.middleware import INTERNAL_PREFIX
from .documents.schemas import Document, DocumentState
from .documents.service import read_document, upload_object_key
from .documents.versions import VersionRecord, newest_first
from .errors import Conflict, NotFound, PayloadTooLarge, ReviewRequired, StorageUnavailable
from .internal_exports import (
    MAX_ARTIFACT_OCTETS,
    _allowed,
    _current_acl_version,
    _requester_context,
    _snapshot,
)
from .internal_v1 import _principal, _scoped, _tenant_of
from .jobs.patches import exportable_section_ids
from .policy import Action, require_scoped
from .realtime.ws_router import _run_access

router = APIRouter(prefix=f"{INTERNAL_PREFIX}/exports", tags=["internal"], include_in_schema=False)
_log = StructuredLogger()

# The stored artefact is capped at 6 MiB (`MAX_ARTIFACT_OCTETS`), and the `original` export is
# the source plus an appendix, so a larger source could never be stored anyway. Reading it would
# only spend API memory on an export that must fail.
MAX_SOURCE_OCTETS: Final = MAX_ARTIFACT_OCTETS
PDF_MAGIC: Final = b"%PDF-"
# A document still being scanned or extracted, rejected or erased is not served. `needs_review`
# is: its bytes are clean and its text exists, a reviewer merely flagged the extraction quality.
_READABLE_STATES: Final = frozenset({DocumentState.READY, DocumentState.NEEDS_REVIEW})
# Both actions, because the bytes leave as part of an export AND are the document's content:
# `export:create` carries the art. 18/21 freeze, `document:read` refuses a quarantined source.
_SOURCE_ACTIONS: Final = (Action.DOCUMENT_READ, Action.EXPORT_CREATE)


async def _assert_readable(request: Request, context: RequestContext, document_id: str) -> Document:
    """`read_document` under each action. Any refusal is `not_found`, indistinguishable from absent."""
    repository = get_adapter(request, "document_repository")
    rights = getattr(request.app.state, "rights_repository", None)
    metadata: Document | None = None
    for action in _SOURCE_ACTIONS:
        try:
            metadata = await read_document(
                context, document_id, repository=repository, rights_repository=rights, action=action
            )
        except AuthorizationError:
            # The role gate answers 403 before the object is looked up. Here that would tell the
            # worker the document exists; the route promises 404 for every ACL refusal (closed).
            raise NotFound("document not found", document_id=document_id) from None
    assert metadata is not None  # _SOURCE_ACTIONS is a non-empty literal
    return metadata


async def _run_document(request: Request, context: RequestContext, run_id: str) -> str:
    """The one document behind the run. Zero is `not_found`; several is a refusal, not a pick."""
    access = await _run_access(request.app, context, run_id)
    if access.tenant_id != str(context.tenant_id):
        raise NotFound("run not found", run_id=run_id)
    document_ids = sorted({record.resource_id for record in access.documents})
    if not document_ids:
        raise NotFound("the run names no readable document", run_id=run_id)
    if len(document_ids) > 1:
        # Choosing one would export a document the requester did not ask to see annotated.
        raise Conflict(
            "the run is backed by several documents", run_id=run_id, reason_code="source_ambiguous"
        )
    return document_ids[0]


async def _cited_versions(
    request: Request, run_filters: dict[str, Any], document_id: str
) -> set[str]:
    """Versions of this document the exported (non-rejected) sections cite."""
    head = await get_adapter(request, "report_version_repository").head(filters=run_filters)
    if head is None:
        raise NotFound("no report version for this run", run_id=run_filters["run_id"])
    keep = set(exportable_section_ids(head))
    return {
        str(citation.version_id)
        for section in head.report.sections
        if section.section_id in keep
        for citation in section.citations
        if str(citation.document_id) == document_id
    }


async def _source_version(
    request: Request, context: RequestContext, document_id: str, run_filters: dict[str, Any]
) -> VersionRecord:
    """The cited version; the newest one when the report cites none of this document's blocks."""
    cited = await _cited_versions(request, run_filters, document_id)
    if len(cited) > 1:
        raise Conflict(
            "the report cites several versions of the source",
            document_id=document_id,
            reason_code="source_ambiguous",
        )
    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "document_id": document_id}, context=context
    )
    repository = get_adapter(request, "document_repository")
    versions = newest_first(list(await repository.versions(filters=filters)))
    chosen = [v for v in versions if not cited or v.version_id in cited]
    if not chosen:
        raise NotFound("version not found", document_id=document_id)
    return chosen[0]


async def _read_original(
    request: Request, context: RequestContext, document_id: str, version: VersionRecord
) -> bytes:
    reader = get_quarantine_writer(request)
    read = getattr(reader, "read_original", None)
    if not callable(read):
        # No storage grant in this deployment: no honest answer (closed, retryable by an operator).
        raise StorageUnavailable("object storage is not configured")
    object_ref = upload_object_key(context, document_id=document_id, version_id=version.version_id)
    try:
        content: bytes = await read(
            object_ref,
            tenant_id=str(context.tenant_id),
            expected_sha256=version.content_hash,
            max_bytes=MAX_SOURCE_OCTETS,
        )
    except PayloadTooLarge:
        raise Conflict(
            "the source exceeds the export cap",
            document_id=document_id,
            reason_code="source_too_large",
        ) from None
    if not content.startswith(PDF_MAGIC):
        # An image upload has no pages to annotate; the worker names `classique` instead.
        raise Conflict(
            "the source is not a PDF", document_id=document_id, reason_code="source_not_pdf"
        )
    return content


def _assert_leased(row: dict[str, Any], service_id: str, export_id: str) -> None:
    """Only the worker holding this export's live claim may read its source (closed otherwise)."""
    if row.get("state") != "running" or row.get("lease_holder") != service_id:
        raise Conflict(
            "the export is not running under this service's lease",
            export_id=export_id,
            reason_code="export_not_leased",
        )


def _assert_shippable(metadata: Document, document_id: str) -> None:
    """Readable lifecycle state, and not Sensitive: the original theme ships the whole file."""
    if metadata.state not in _READABLE_STATES:
        raise Conflict(
            "the source is not in a readable state",
            document_id=document_id,
            reason_code="source_not_readable",
        )
    if Sensitivity.resolve(metadata.sensitivity) is Sensitivity.SENSITIVE:
        raise Conflict(
            "a Sensitive document cannot be exported whole",
            document_id=document_id,
            reason_code="source_sensitive",
        )


@router.get("/{export_id}/source", summary="The run's original PDF, read as the requester")
async def read_export_source(
    request: Request, export_id: Annotated[str, Path(max_length=64)]
) -> Response:
    principal = _principal(request, _allowed(request))
    scoped = _scoped(_tenant_of(request), export_id=export_id)
    tenant_id = scoped["tenant_id"]
    row = await _snapshot(request, scoped, export_id)
    _assert_leased(row, principal.service_id, export_id)
    run_id = str(row["run_id"])
    run_filters = {"tenant_id": tenant_id, "run_id": run_id}

    review = await get_adapter(request, "run_repository").review_record(filters=run_filters)
    if review is None or review.decision != "approve":
        raise ReviewRequired("the run's review is not an approval", run_id=run_id)
    acl_version = await _current_acl_version(request, tenant_id, str(row["acl_version"]))
    context = _requester_context(row, tenant_id, acl_version=acl_version)

    document_id = await _run_document(request, context, run_id)
    _assert_shippable(await _assert_readable(request, context, document_id), document_id)
    version = await _source_version(request, context, document_id, run_filters)
    content = await _read_original(request, context, document_id, version)
    # The re-check on the result: the ACL may have changed while the bytes were in flight.
    await _assert_readable(request, context, document_id)

    _log.info(
        "internal.export.source_read",
        export_id=export_id,
        run_id=run_id,
        document_id=document_id,
        version_id=version.version_id,
        service_id=principal.service_id,
        byte_count=len(content),
    )
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Cache-Control": "no-store",
            "X-Document-Id": document_id,
            "X-Version-Id": version.version_id,
            "X-Content-Sha256": version.content_hash,
        },
    )


__all__ = ["MAX_SOURCE_OCTETS", "router"]

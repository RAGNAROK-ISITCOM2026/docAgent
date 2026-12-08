"""The original upload of one version, for the in-app viewer (`GET .../versions/{id}/original`).

The ordering is the reader's (`service.read_document_text`), with two more gates the maintainer
set for originals:

    document:read (role, tenant, ACL, quarantine, open erasure)  ->  not frozen (art. 18)
      -> accepted lifecycle state  ->  tenant-scoped version read  ->  object read (tenant
      prefix, digest = the version's content hash, size cap)  ->  PDF magic  ->  RE-CHECK

Any sensitivity is served: whoever may read the document's text may see its pages. A frozen
document is refused (409 `document_restricted`) even though its text stays readable, because
showing the original is new processing of the file, not storage. The bytes are document content:
nothing here logs them, their digest or a filename (the API stores no filename).
"""

from __future__ import annotations

from typing import Any, Final

from docagent_shared import RequestContext

from ..errors import Conflict, NotFound, PayloadTooLarge, StorageUnavailable
from ..policy import Action, require_scoped
from .schemas import DocumentState
from .service import _with_restrictions, read_document, upload_object_key
from .versions import VersionRecord

PDF_MAGIC: Final = b"%PDF-"
# Clean bytes exist from `accepted` on; earlier states are still being scanned, later ones gone.
VIEWABLE_STATES: Final = frozenset(
    {
        DocumentState.ACCEPTED,
        DocumentState.EXTRACTING,
        DocumentState.READY,
        DocumentState.NEEDS_REVIEW,
    }
)


async def _gate(
    context: RequestContext, document_id: str, *, repository: Any, rights_repository: Any
) -> None:
    """document:read, then the freeze and the lifecycle. Run before AND after the object read."""
    metadata = await read_document(
        context,
        document_id,
        repository=repository,
        rights_repository=rights_repository,
        action=Action.DOCUMENT_READ,
    )
    row = await repository.get(
        filters=require_scoped(
            {"tenant_id": str(context.tenant_id), "document_id": document_id}, context=context
        )
    )
    if row is None:
        raise NotFound("document not found", document_id=document_id)
    acl = await _with_restrictions(
        row.acl,
        tenant_id=str(context.tenant_id),
        document_id=document_id,
        rights_repository=rights_repository,
    )
    if acl.frozen:
        raise Conflict(
            "the document is restricted", document_id=document_id, reason_code="document_restricted"
        )
    if metadata.state not in VIEWABLE_STATES:
        raise Conflict(
            "the original is not available in this state",
            document_id=document_id,
            reason_code="original_not_available",
        )


async def _version(
    context: RequestContext, document_id: str, version_id: str, *, repository: Any
) -> VersionRecord:
    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "document_id": document_id, "version_id": version_id},
        context=context,
    )
    for version in await repository.versions(filters=filters):
        if version.version_id == version_id and version.document_id == document_id:
            return version  # type: ignore[no-any-return]
    raise NotFound("version not found", document_id=document_id)


async def read_original_pdf(
    context: RequestContext,
    document_id: str,
    version_id: str,
    *,
    repository: Any,
    rights_repository: Any,
    reader: Any,
    max_bytes: int,
) -> bytes:
    """The version's original PDF bytes, or a typed refusal. See the module for the order."""
    await _gate(context, document_id, repository=repository, rights_repository=rights_repository)
    version = await _version(context, document_id, version_id, repository=repository)
    read = getattr(reader, "read_original", None)
    if not callable(read):
        raise StorageUnavailable("object storage is not configured")
    try:
        content: bytes = await read(
            upload_object_key(context, document_id=document_id, version_id=version_id),
            tenant_id=str(context.tenant_id),
            expected_sha256=version.content_hash,
            max_bytes=max_bytes,
        )
    except PayloadTooLarge:
        raise Conflict(
            "the original exceeds the viewing cap",
            document_id=document_id,
            reason_code="original_too_large",
        ) from None
    if not content.startswith(PDF_MAGIC):
        raise Conflict(
            "the original is not a PDF", document_id=document_id, reason_code="original_not_pdf"
        )
    # The re-check: a grant revoked, a freeze or an erasure opened while the bytes were read.
    await _gate(context, document_id, repository=repository, rights_repository=rights_repository)
    return content


__all__ = ["PDF_MAGIC", "VIEWABLE_STATES", "read_original_pdf"]

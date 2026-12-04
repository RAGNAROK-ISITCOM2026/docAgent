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
from ..errors import InternalError, NotFound
from ..policy import (
    AclRecord,
    Action,
    QuotaPolicy,
    enforce_upload_caps,
    filter_results,
    require_permission,
    require_scoped,
)
from ..policy.acl import ResourceState, evaluate, with_privacy_flags
from ..policy.audit import record as record_decision
from ..privacy.service import restriction_for_object
from .quarantine import AntivirusVerdict, GateResult, evaluate_gate
from .schemas import Document, DocumentPage, DocumentState, UploadDeclaration
from .validation import UploadCaps, validate_declared_size, validate_media_type
from .versions import VersionRecord, content_hash, new_version, newest_first, object_key

_log = StructuredLogger()


@dataclass(frozen=True, slots=True)
class DocumentRow:
    """What the repository returns: the authorization facts and the metadata, never the bytes."""

    acl: AclRecord
    metadata: Document


@dataclass(frozen=True, slots=True)
class NewDocument:
    """One accepted upload, ready to be stored: the row, its first version and the object ref.

    No bytes and no filename. The name the browser sent is deliberately not carried: it is
    personal data, nothing downstream needs it, and `core.logging` forbids the field name outright.
    """

    tenant_id: str
    corpus_id: str
    owner_principal: str
    # `{tenant_id}/{document_id}/{version_id}`, built by `versions.object_key`, so a key that no
    # tenant scope could have produced cannot be stored.
    object_key: str
    row: DocumentRow
    version: VersionRecord
    # `documents.mime_type` and `documents.byte_size` are NOT NULL and neither is derivable from
    # `Document`, which carries no size and no media type. Both are the *validated* values, not
    # the declared ones: `accept_upload` has already run `validate_media_type` against the magic
    # bytes and `validate_declared_size` against the real length, so what lands here is the
    # checked fact. Optional only so the pure-domain tests can build a record without them; a SQL
    # repository refuses a record that omits them rather than inventing a media type.
    mime_type: str | None = None
    byte_size: int | None = None
    # The GDPR basis under which this document is held. Absent is a meaningful state, not a gap:
    # `documents.is_processable` is generated as clean-scan AND legal_basis AND purpose AND not
    # erased, so a document with no basis is unreadable until one is recorded — CLAUDE.md section
    # 4 ("no legal basis and purpose -> corpus blocked") enforced by the schema. Never defaulted:
    # inventing a legal basis is the one value in this system that must come from the tenant.
    legal_basis: str | None = None
    purpose: str | None = None


class DocumentRepository(Protocol):
    async def insert(self, record: NewDocument) -> None: ...

    async def record_ocr(
        self,
        *,
        filters: Mapping[str, Any],
        state: DocumentState,
        page_count: int | None,
        ir_object_ref: str | None,
        ir_sha256: str | None,
        error_code: str | None,
    ) -> None:
        """Apply an OCR outcome to one version. Called only from `/internal/v1`, and the state
        transition is validated by the caller against `quarantine.may_transition` first.

        `ir_sha256` is `sha256:<hex>` and is what makes a version *readable*:
        `document_versions_ready_needs_ir` requires it next to `ir_storage_key`, so a port handed
        the IR's reference without its hash could record where the IR lives and never mark the
        version ready. It was absent here, and that is exactly what happened.
        """
        ...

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
    context: RequestContext,
    document_id: str,
    *,
    repository: DocumentRepository,
    rights_repository: Any | None = None,
    action: Action = Action.DOCUMENT_READ,
) -> Document:
    """Read one document's metadata, or report `not_found`.

    `action` is the authorisation this read is performed under, and it defaults to the strict
    one. Three of the four callers are re-checks on a content path - the export download's
    source check, the findings check, and the upload's own - and every one of them must stay
    DOCUMENT_READ: `policy/acl.py:evaluate` step 3 refuses that action while a document is
    quarantined, which is what stops an artefact built from an unscanned source from being
    released. `test_a_quarantined_source_refuses_the_artefact` exists for exactly that and
    catches it if this default is ever widened.

    `GET /documents/{id}` passes DOCUMENT_LIST instead, because what it returns is the metadata
    the caller can already obtain from `list_documents` under that same action - id, corpus,
    state, sensitivity, page count, hash, created_at. Gating identical bytes on the stricter
    action meant a depositor saw their own document in the list, clicked it, and got
    "Page introuvable": `authz.denied action=document:read reason_code=quarantined` became a
    404 that protected nothing, the list having disclosed existence and state one request
    earlier. Content stays sealed either way - `list_versions` requires VERSION_LIST and
    `QA_ASK` is in the same refused set.

    `rights_repository` is how an open GDPR request reaches the predicate. `policy.acl.evaluate`
    already refuses a blocked or frozen object, but nothing used to *set* either flag, so both
    branches were unreachable and an art. 18 restriction blocked nothing. It is optional only so
    the pure-domain tests can call this with a document repository alone; when it is absent the
    overlay is skipped and the behaviour is the (unrestricted) status quo, which is why the
    composition root always wires it.
    """
    # Role gate first: it reveals nothing about the object, so a role failure is a plain 403.
    require_permission(context, action)

    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "document_id": document_id}, context=context
    )
    row = await repository.get(filters=filters)
    if row is None:
        raise NotFound("document not found", document_id=document_id)

    acl = await _with_restrictions(
        row.acl,
        tenant_id=str(context.tenant_id),
        document_id=document_id,
        rights_repository=rights_repository,
    )
    row = DocumentRow(acl=acl, metadata=row.metadata)
    decision = evaluate(context, row.acl, action)
    record_decision(decision, context, resource_id=document_id)
    if not decision.allow:
        # Deliberately indistinguishable from "does not exist".
        raise NotFound("document not found", document_id=document_id)

    # Re-check on the assembled result: between the first check and now, the row is what we have.
    if not filter_results(context, [row.acl], action):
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
    context: RequestContext,
    document_id: str,
    *,
    repository: DocumentRepository,
    rights_repository: Any | None = None,
) -> tuple[VersionRecord, ...]:
    # Reading versions is reading the document: the same 404-not-403 rule applies.
    await read_document(
        context, document_id, repository=repository, rights_repository=rights_repository
    )
    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "document_id": document_id}, context=context
    )
    return tuple(newest_first(list(await repository.versions(filters=filters))))


async def read_document_text(
    context: RequestContext,
    document_id: str,
    version_id: str | None,
    *,
    repository: DocumentRepository,
    reader: Any,
    rights_repository: Any | None = None,
) -> tuple[VersionRecord, dict[str, Any]]:
    """The extracted text of one version: the ACL-checked read of its stored Document IR.

    The ordering is the rule, not a preference (`CLAUDE.md` section 2):

      permission -> ACL'd document read -> tenant-scoped version read -> object read -> RE-CHECK

    `read_document` is the gate and it runs first, so a quarantined document, another tenant's
    document and a document that does not exist are all `not_found` before a single byte is
    fetched. The re-check afterwards is what the rule's second half asks for: the object came
    from outside PostgreSQL, so the IR's own `tenant_id` and `document_id` are compared against
    the request's before the text is returned. An object that disagrees is refused rather than
    rendered, which is the case a tenant-prefix bug would otherwise present as a successful read.

    Returns the version and the raw IR mapping; the route projects it. Raises `NotFound` when no
    IR has been written yet — a document that is accepted but not yet extracted has no text, and
    that is a legitimate answer rather than an error.
    """
    await read_document(
        context, document_id, repository=repository, rights_repository=rights_repository
    )
    scope: dict[str, Any] = {"tenant_id": str(context.tenant_id), "document_id": document_id}
    if version_id:
        scope["version_id"] = version_id
    filters = require_scoped(scope, context=context)
    versions = newest_first(list(await repository.versions(filters=filters)))
    if not versions:
        raise NotFound("version not found", document_id=document_id)
    version = versions[0]
    if not version.ir_object_ref:
        # Extracted nothing *yet*. Distinct from a failure, and the reader says so.
        raise NotFound("no extracted text for this version", document_id=document_id)

    payload = await reader.read_document_json(
        version.ir_object_ref,
        tenant_id=str(context.tenant_id),
        expected_sha256=version.ir_sha256,
    )

    # The re-check. Identifiers only: nothing from the payload is echoed into the error.
    if str(payload.get("tenant_id") or "") != str(context.tenant_id):
        raise NotFound("version not found", document_id=document_id)
    if str(payload.get("document_id") or "") != document_id:
        raise NotFound("version not found", document_id=document_id)
    return version, payload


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


async def store_upload(
    context: RequestContext,
    accepted: AcceptedUpload,
    *,
    declaration: UploadDeclaration,
    repository: DocumentRepository,
    now: datetime,
    # The basis the corpus gate resolved for this upload, threaded through so the row records
    # which one it passed under. Optional with a None default so the pure-domain tests that
    # construct an upload without a register keep working; a None simply leaves the columns
    # NULL, which is the pre-existing (and honest) "no basis recorded" state.
    legal_basis: str | None = None,
    purpose: str | None = None,
) -> DocumentRow:
    """Persist the gated upload and its first version, then prove the row is tenant-scoped.

    `accept_upload` decided the state; this function only records it. The ACL record is built here
    rather than by the repository because the grant is a policy fact: the uploader is the only
    principal on a brand-new document, `roles_allowed` is empty, and the state is whatever the
    quarantine gate said — a quarantined document is therefore unreadable by its own uploader
    until the gate releases it, which is the intended behaviour and not a bug to work around.

    The re-read at the end is the "check the ACL again on the result" rule applied to a write: the
    row is fetched back through the same tenant-scoped filter a reader would use, so a repository
    that stored it under the wrong tenant fails the request instead of silently succeeding.
    """
    require_permission(context, Action.DOCUMENT_UPLOAD)

    object_ref = object_key(str(context.tenant_id), accepted.document_id, accepted.version_id)
    acl = AclRecord(
        resource_id=accepted.document_id,
        tenant_id=str(context.tenant_id),
        corpus_id=declaration.corpus_id,
        acl_version=context.acl_version,
        # The gate's state, mapped by value: both enums are the same vocabulary on purpose, and
        # a value the ACL layer does not know must not silently become a readable one.
        state=_resource_state(accepted.state),
        sensitivity=accepted.sensitivity,
        principals=frozenset({context.user_id}) if context.user_id else frozenset(),
        roles_allowed=frozenset(),
        # Indexing is opt-in per document; an upload never enables it.
        rag_enabled=False,
    )
    metadata = Document(
        document_id=accepted.document_id,
        corpus_id=declaration.corpus_id,
        state=accepted.state,
        sensitivity=accepted.sensitivity,
        page_count=declaration.declared_page_count,
        content_hash=accepted.content_hash,
        needs_review=False,
        created_at=now,
        rag_enabled=False,
    )
    version = new_version(
        document_id=accepted.document_id,
        version_id=accepted.version_id,
        data_hash=accepted.content_hash,
        created_at=now,
    )
    await repository.insert(
        NewDocument(
            tenant_id=str(context.tenant_id),
            corpus_id=declaration.corpus_id,
            owner_principal=context.user_id or "",
            object_key=object_ref,
            row=DocumentRow(acl=acl, metadata=metadata),
            version=version,
            # Validated in `accept_upload` against the magic bytes and the real length, so these
            # are the checked facts rather than the client's claims.
            mime_type=declaration.declared_media_type,
            byte_size=declaration.declared_byte_count,
            # The basis the gate actually resolved, not a restatement of the request. Both
            # columns were left NULL, so `documents.is_processable` - generated as clean-scan
            # AND legal_basis AND purpose AND not erased - was false for every document ever
            # uploaded, and would have stayed false after a clean scan. The gate had the entry
            # in hand and the row did not record which basis it passed under, which is also the
            # question an auditor asks first.
            legal_basis=legal_basis,
            purpose=purpose,
        )
    )

    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "document_id": accepted.document_id},
        context=context,
    )
    stored = await repository.get(filters=filters)
    if stored is None or str(stored.acl.tenant_id) != str(context.tenant_id):
        # The write did not land where the caller's tenant can see it. Report a failure rather
        # than a document id the caller will never be able to read.
        raise InternalError(
            "stored document is not visible under the caller's tenant scope",
            reason_code="write_not_scoped",
            document_id=accepted.document_id,
        )
    _log.info(
        "document.persisted",
        document_id=accepted.document_id,
        version_id=accepted.version_id,
        state=accepted.state.value,
        sensitivity=accepted.sensitivity.value,
    )
    return stored


async def _with_restrictions(
    record: AclRecord,
    *,
    tenant_id: str,
    document_id: str,
    rights_repository: Any | None,
) -> AclRecord:
    """Stamp the open rights requests' effects onto the record before it is evaluated.

    `with_privacy_flags` is monotonic, so this can only ever add a restriction. A repository that
    cannot answer is the one case worth stating: the request is refused rather than evaluated
    without the overlay, because "we could not check whether this document is frozen" must not
    resolve to "it is not frozen".
    """
    if rights_repository is None:
        return record
    try:
        effects = await restriction_for_object(
            tenant_id=tenant_id, document_id=document_id, repository=rights_repository
        )
    except Exception as exc:
        _log.error(
            "document.restriction.unavailable",
            document_id=document_id,
            reason_code="restriction_unavailable",
        )
        raise InternalError(
            "the restriction register could not be read",
            reason_code="restriction_unavailable",
            document_id=document_id,
        ) from exc
    return with_privacy_flags(record, access_blocked=effects.access_blocked, frozen=effects.frozen)


async def assert_sources_readable(
    context: RequestContext,
    sources: Sequence[Mapping[str, Any]],
    *,
    repository: DocumentRepository,
    rights_repository: Any | None = None,
    stage: str,
) -> None:
    """Every source of a derived artefact must still be readable, **now**.

    This is the download-time half of the export rule. An artefact records which document
    versions it was built from; the fact that it exists proves those were readable *then*, and
    proves nothing about now. A document frozen under art. 18 or 21, erased, or simply removed
    from a caller's ACL since must refuse the derived artefact too — otherwise an export is a
    way to keep reading a document after the right to read it ended.

    It reuses `read_document`, deliberately: the tenant filter inside the query, the ACL
    predicate, the privacy overlay and the 404-not-403 rule are all already there, and a second
    implementation of them is a second thing to get wrong. One unreadable source refuses the
    whole artefact — a partially authorised export is not a thing that can be served.

    An empty `sources` refuses. Nothing to check must never read as everything allowed.
    """
    if not sources:
        raise NotFound("not found", reason_code="no_sources")
    for source in sources:
        document_id = str(source.get("document_id") or "")
        if not document_id:
            raise NotFound("not found", reason_code="source_without_document")
        # Raises `not_found` for an unreadable source, which is the right answer here too: a
        # caller who may not read the source must not learn that the export exists.
        await read_document(
            context,
            document_id,
            repository=repository,
            rights_repository=rights_repository,
        )
    _log.info(
        "export.sources_rechecked",
        result_count=len(sources),
        action=stage,
        correlation_id=str(context.correlation_id),
    )


def upload_object_key(context: RequestContext, *, document_id: str, version_id: str) -> str:
    """The object reference an upload will be stored under; also what the scanner is given."""
    return object_key(str(context.tenant_id), document_id, version_id)


def _resource_state(state: DocumentState) -> ResourceState:
    try:
        return ResourceState(state.value)
    except ValueError:
        # An unclassified state is not readable. Fail closed rather than default to READY.
        return ResourceState.QUARANTINED


__all__ = [
    "AcceptedUpload",
    "DocumentRepository",
    "DocumentRow",
    "NewDocument",
    "accept_upload",
    "assert_sources_readable",
    "list_documents",
    "list_versions",
    "read_document",
    "store_upload",
    "upload_object_key",
]

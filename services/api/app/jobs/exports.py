"""`GET /api/v1/exports/{export_id}` and its manifest — the download side of an export.

`POST /exports` queued a render and returned a `Job`; nothing could then fetch the result. These
two routes close that, and the whole interest is in *when* authorization happens.

**The ACL is re-checked at download time against the artefact's recorded sources, never
inherited from export time.** A document can be frozen under art. 18 or 21, or erased, after the
artefact was written. An artefact sitting in object storage is not evidence that fetching it is
still allowed — only that it was allowed once. So the manifest's `sources` are read, each one
goes back through the ordinary document read path (tenant filter inside the query, the ACL
predicate, the art. 18 overlay, the 404-not-403 rule), and a single source that no longer passes
refuses the whole download. Same argument as authorising an approval at approval time rather
than at page load.

Why this re-derives the check instead of importing `worker-agent`'s `assert_export_allowed`,
which does the same job at render time: that function belongs to another deployment unit, and
importing it would make the API depend on a worker — the dependency runs the other way. Nor is
this a second copy of a rule: it is `documents.service`'s existing read path, which is the
authorization layer an API request is supposed to go through and the one that already picks up
the privacy overlay.

The manifest carries **no URL and no token**, by design: a manifest is a record, not a
capability. `content_hash` is over the exact stored bytes, so what a client received is
verifiable.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Annotated, Any, Protocol

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import StreamingResponse

from ..core.deps import ContextDep, get_adapter, get_document_repository, get_rights_repository
from ..core.logging import StructuredLogger
from ..documents.service import assert_sources_readable
from ..errors import Conflict, ExportPending, ExportRenderFailed, NotFound
from ..policy import Action, require_permission, require_scoped

router = APIRouter(tags=["exports"])
_log = StructuredLogger()

# Measured by teammate E across all four formats. Only pdf is paginated; the other three report
# `page_count: 0` because they have no pages, not because the count is unknown.
MEDIA_TYPES: dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "json": "application/json",
    "csv": "text/csv; charset=utf-8",
}

# Anything that would turn a record into a capability. Stripped from the manifest on the way out
# even though nothing should be writing them, because the cost of the check is nil and the cost
# of a signed URL in an audit record is a leaked document.
_CAPABILITY_FIELDS = ("url", "download_url", "signed_url", "token", "signature")


class ExportArtifact(Protocol):
    """One stored artefact and the manifest that records it."""

    @property
    def manifest(self) -> Mapping[str, Any]: ...

    def chunks(self) -> AsyncIterator[bytes]: ...


class ArtifactStore(Protocol):
    """Where a rendered export lives. The API reads it; `worker-agent` writes it.

    `get` returns `None` for an unknown export **and** for another tenant's, because the route
    must not be able to tell those apart. A render still in flight is a different answer, which
    is what `status_of` is for: a client should retry rather than conclude the export is gone.
    """

    async def get(self, *, filters: Mapping[str, Any]) -> ExportArtifact | None: ...

    async def status_of(self, *, filters: Mapping[str, Any]) -> str | None: ...


def get_artifact_store(request: Request) -> Any:
    return get_adapter(request, "artifact_store")


@router.get(
    "/exports/{export_id}",
    summary="Fetch a rendered export artefact",
    responses={
        403: {"description": "A source is frozen, erased or no longer readable"},
        404: {"description": "Unknown, or not this tenant's - deliberately the same"},
        409: {"description": "Still rendering, or the renderer refused this format and locale"},
    },
)
async def read_export(
    context: ContextDep,
    export_id: Annotated[str, Path(max_length=64)],
    store: Annotated[object, Depends(get_artifact_store)],
    documents: Annotated[object, Depends(get_document_repository)],
    rights: Annotated[object, Depends(get_rights_repository)],
) -> StreamingResponse:
    """Stream the artefact, after re-authorising it against what it was made from."""
    require_permission(context, Action.EXPORT_CREATE)
    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "export_id": export_id}, context=context
    )

    artifact = await store.get(filters=filters)  # type: ignore[attr-defined]
    if artifact is None:
        await _refuse_absent(store, filters, export_id, context=context)
    manifest = artifact.manifest

    # The re-check, before a single byte is opened rather than after they are sent.
    await assert_sources_readable(
        context,
        _sources_of(manifest),
        repository=documents,  # type: ignore[arg-type]
        rights_repository=rights,
        stage="download",
    )

    media_type = _media_type(manifest)
    primary = _primary(manifest)
    _log.info(
        "export.downloaded",
        export_id=export_id,
        run_id=str(manifest.get("run_id", "")),
        kind=str(manifest.get("format", "")),
        byte_count=int(primary.get("byte_size", 0) or 0),
    )
    return StreamingResponse(
        artifact.chunks(),
        media_type=media_type,
        headers={
            # The hash of the exact stored bytes: an ETag is a hash of the body, so this is what
            # an ETag is for, and it lets the client verify what it received.
            "ETag": f'"{primary.get("content_hash", "")}"',
            # A tenant's document, not a cacheable asset.
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/exports/{export_id}/manifest",
    summary="The export manifest - what was exported, from which sources, and its hash",
    responses={
        403: {"description": "A source is frozen, erased or no longer readable"},
        404: {"description": "Unknown, or not this tenant's - deliberately the same"},
    },
)
async def read_export_manifest(
    context: ContextDep,
    export_id: Annotated[str, Path(max_length=64)],
    store: Annotated[object, Depends(get_artifact_store)],
    documents: Annotated[object, Depends(get_document_repository)],
    rights: Annotated[object, Depends(get_rights_repository)],
) -> dict[str, Any]:
    """The audit record for an export.

    Authorized exactly as the artefact is, and for the same reason: the manifest names every
    source document and version the export was built from, so reading it reveals what a frozen or
    erased document was used for even when the bytes themselves are withheld.
    """
    require_permission(context, Action.EXPORT_CREATE)
    filters = require_scoped(
        {"tenant_id": str(context.tenant_id), "export_id": export_id}, context=context
    )
    artifact = await store.get(filters=filters)  # type: ignore[attr-defined]
    if artifact is None:
        await _refuse_absent(store, filters, export_id, context=context)
    manifest = dict(artifact.manifest)

    await assert_sources_readable(
        context,
        _sources_of(manifest),
        repository=documents,  # type: ignore[arg-type]
        rights_repository=rights,
        stage="manifest",
    )
    _log.info("export.manifest_read", export_id=export_id, run_id=str(manifest.get("run_id", "")))
    return project_manifest(manifest, export_id=export_id, user_id=context.user_id)


# Copied as stored: identifiers, counts and the review/validation proofs.
_PROJECTED_FIELDS: tuple[str, ...] = (
    "manifest_id",
    "tenant_id",
    "run_id",
    "contract_version",
    "format",
    "locale",
    "include_citations",
    "section_count",
    "citation_count",
    "unsupported_section_ids",
    "validation",
    "review",
    "exported_at",
    "expires_at",
)


def project_manifest(stored: Mapping[str, Any], *, export_id: str, user_id: str) -> dict[str, Any]:
    """The worker's audit record, projected to `schemas/export-manifest.json`.

    The stored manifest carries `requested_by_id` (which can be an email), `requested_by_roles`,
    `correlation_id` and the full citation list: audit facts the browser has no use for, so they
    are dropped here rather than filtered by the client. `download` names the export and the
    caller it is served to; each download is re-authorised per request, so it carries no URL and
    no token (`_CAPABILITY_FIELDS` can never appear).
    """
    out = {field: stored[field] for field in _PROJECTED_FIELDS if stored.get(field) is not None}
    primary = _primary(stored)
    out["artifact_ref"] = str(primary.get("path") or stored.get("manifest_of") or export_id)
    out["content_hash"] = primary.get("content_hash")
    out["byte_size"] = int(primary.get("byte_size") or 0)
    # `sources` in the contract is provenance (page and block), which the stored manifest keeps
    # in `citations`; its own `sources` are document versions only. Deduplicated, capped at the
    # contract's 500.
    seen: dict[tuple[Any, ...], dict[str, Any]] = {}
    for citation in stored.get("citations") or ():
        if not isinstance(citation, Mapping):
            continue
        source = {
            key: citation.get(key)
            for key in ("document_id", "version_id", "source_hash", "page_number", "block_id")
        }
        seen.setdefault(tuple(source.values()), source)
    out["sources"] = list(seen.values())[:500]
    download: dict[str, Any] = {
        "reference": export_id,
        "bound_user_id": user_id[:64],
        "revoked": False,
    }
    if stored.get("expires_at") is not None:
        download["expires_at"] = stored["expires_at"]
    out["download"] = download
    for forbidden in _CAPABILITY_FIELDS:
        out.pop(forbidden, None)
    return out


async def _refuse_absent(
    store: Any, filters: Mapping[str, Any], export_id: str, *, context: Any
) -> None:
    """No artefact: say whether it is still coming, or that there is nothing. Never both.

    `require_scoped` runs again here, on filters the caller already scoped. That is not
    redundant: this helper performs a read of its own, and a helper that reads deserves its own
    assertion rather than trusting that whoever called it scoped the query. CLAUDE.md section 2
    asks for the tenant filter before the read *and* re-checked, and an argument-passing
    convention is only a convention until something enforces it. It also happens to be what the
    static gate can see — it cannot follow a parameter across a function boundary, and the honest
    way to satisfy that is to make the invariant local rather than to exempt the line.
    """
    scoped = require_scoped(filters, context=context)
    state = await store.status_of(filters=scoped)
    if state in {"pending", "queued", "running"}:
        # The job exists and the render has not finished. Retryable, so not a 404: the browser
        # polls on exactly this (409 with `retryable: true`).
        raise ExportPending(
            "the export is still rendering", export_id=export_id, reason_code="export_pending"
        )
    if state == "renderer_unavailable":
        # pdf with an RTL locale is the known case. A typed refusal naming the alternative rather
        # than a 500: the Arabic PDF engine failing loudly is deliberate, and DOCX is the Arabic
        # path today because it carries Arabic properly.
        raise Conflict(
            "this format cannot be rendered for this locale",
            export_id=export_id,
            reason_code="export_renderer_unavailable",
            # A format code, so the surface can offer the alternative without parsing prose.
            kind="docx",
        )
    if state == "failed":
        raise ExportRenderFailed(
            "the export failed", export_id=export_id, reason_code="export_failed"
        )
    raise NotFound("export not found", export_id=export_id)


def _primary(manifest: Mapping[str, Any]) -> Mapping[str, Any]:
    """The artefact this manifest is `manifest_of`, or the first one recorded."""
    artifacts = manifest.get("artifacts") or ()
    wanted = manifest.get("manifest_of")
    for artifact in artifacts:
        if isinstance(artifact, Mapping) and artifact.get("path") == wanted:
            return artifact
    first = artifacts[0] if artifacts else None
    return first if isinstance(first, Mapping) else {}


def _media_type(manifest: Mapping[str, Any]) -> str:
    """The format's own media type, taken from the manifest and never from the request.

    A client does not get to choose how the bytes are labelled: a server-chosen type plus
    `X-Content-Type-Options: nosniff` is what stops a stored artefact being served as something a
    browser will execute. An unrecognised format is refused rather than guessed.
    """
    recorded = str(_primary(manifest).get("media_type") or "")
    if recorded in MEDIA_TYPES.values():
        return recorded
    media_type = MEDIA_TYPES.get(str(manifest.get("format") or ""))
    if media_type is None:
        raise Conflict(
            "the stored artefact has no recognised media type",
            reason_code="export_format_unknown",
        )
    return media_type


def _sources_of(manifest: Mapping[str, Any]) -> Sequence[Mapping[str, Any]]:
    """`manifest.sources` — the document and version pairs the export was built from.

    An empty set refuses rather than passing. An export naming no source cannot be re-authorised
    against anything, and "nothing to check" must never read as "everything allowed".
    """
    kept = [source for source in manifest.get("sources") or () if isinstance(source, Mapping)]
    if not kept:
        raise NotFound("export not found", reason_code="export_has_no_sources")
    return kept


__all__ = ["MEDIA_TYPES", "ArtifactStore", "ExportArtifact", "project_manifest", "router"]

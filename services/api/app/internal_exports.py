"""The four `/internal/v1/exports` routes the export worker drives.

| route | port (`services/worker-agent/export/jobs.py`) |
| --- | --- |
| `POST  /internal/v1/exports/{export_id}/claim`    | `ExportLedgerPort.claim` |
| `GET   /internal/v1/exports/{export_id}/result`   | `ExportResultPort.fetch` + `ExportAclPort.permissions` |
| `PUT   /internal/v1/exports/{export_id}/artifact` | `ArtifactSinkPort.put` |
| `PATCH /internal/v1/exports/{export_id}`          | `ExportLedgerPort.finish` |
| `GET   /internal/v1/exports/{export_id}/source`   | `ExportSourcePort.fetch` — in `internal_export_source.py` |

Same trust checks as the rest of the internal surface (`internal_v1._principal`, `_tenant_of`,
`_scoped`), against a separate allowlist (`API_INTERNAL_EXPORT_SERVICE_IDS`): the export worker
cannot read a run command, and the agent worker cannot render an export.

**The result is read AS THE REQUESTER, and the approval is re-checked at render time.** The
requester snapshot was recorded by `POST /exports` (the job row holds neither the run nor who
asked). The ACL version is the CURRENT one, so a revocation since the request refuses the render.
A run whose review is not `approve` is refused (409) even though `POST /exports` checked it: the
decision is read again here because time has passed.

**The report exported is the head report version minus rejected sections**
(`jobs.patches.exportable_section_ids`), so an edit after approval can only remove or restore
sections of the approved report, never add text.

Shapes:

```
POST  /exports/{export_id}/claim     body {attempt: 1..100}
      200 -> {claimed, export_id, attempt, reason}   reason in {already_settled, null}
      423 -> a live lease is held (transient)        404 -> unknown / other tenant
GET   /exports/{export_id}/result
      200 -> {report, validation, review, ctx, permissions[]}
      409 -> the run's review is not `approve`       404 -> unknown / no report version
PUT   /exports/{export_id}/artifact  body {manifest, media_type, content_b64}  (<= 6 MiB decoded)
      200 -> {stored: true|false}    false = same bytes already stored (idempotent)
      409 -> different bytes already stored (never overwritten)
PATCH /exports/{export_id}           body {terminal: true, failed, failure_code?}
      200 -> {settled: true}
```

Logs carry identifiers, counts and codes only: never the report, the manifest's requester or
the bytes.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

from docagent_shared import CorrelationId, RequestContext, Role, RunId, TenantId
from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, ConfigDict, Field

from .core.deps import get_adapter
from .core.logging import StructuredLogger
from .core.middleware import INTERNAL_PREFIX
from .errors import Conflict, NotFound, ReviewRequired, RunClaimHeld, ValidationFailed
from .internal_v1 import _principal, _scoped, _tenant_of
from .jobs.exports import MEDIA_TYPES
from .jobs.patches import exportable_section_ids

router = APIRouter(prefix=f"{INTERNAL_PREFIX}/exports", tags=["internal"], include_in_schema=False)
_log = StructuredLogger()

MAX_ARTIFACT_OCTETS: Final = 6 * 1024 * 1024
_ROLE_VALUES: Final = frozenset(role.value for role in Role)
_CODE: Final = r"^[a-z0-9_.]{1,64}$"


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ClaimBody(_Model):
    attempt: int = Field(ge=1, le=100)


class ClaimAnswer(_Model):
    claimed: bool
    export_id: str
    attempt: int
    reason: Literal["already_settled"] | None = None


class ArtifactBody(_Model):
    manifest: dict[str, Any] = Field(repr=False)
    media_type: str = Field(max_length=128)
    # 6 MiB of bytes is ~8 MiB of base64; the decoded size is what is capped.
    content_b64: str = Field(repr=False, max_length=8_400_000)


class ArtifactAnswer(_Model):
    stored: bool


class FinishBody(_Model):
    terminal: Literal[True]
    failed: bool
    failure_code: Annotated[str, Field(pattern=_CODE)] | None = None


class FinishAnswer(_Model):
    settled: Literal[True] = True


def _allowed(request: Request) -> tuple[str, ...]:
    allowed: tuple[str, ...] = request.app.state.settings.internal_export_service_ids
    return allowed


async def _snapshot(request: Request, scoped: dict[str, Any], export_id: str) -> dict[str, Any]:
    row: dict[str, Any] | None = await get_adapter(request, "artifact_store").snapshot(
        filters=scoped
    )
    if row is None:
        raise NotFound("export not found", export_id=export_id)
    return row


async def _current_acl_version(request: Request, tenant_id: str, recorded: str) -> str:
    """The tenant's ACL version NOW. A revocation since the request must refuse the render."""
    registry = getattr(request.app.state, "acl_version_registry", None)
    current = getattr(registry, "current", None)
    if current is None:
        return recorded
    value = current(tenant_id)
    if hasattr(value, "__await__"):
        value = await value
    return str(value or recorded)


def _requester_context(row: dict[str, Any], tenant_id: str, *, acl_version: str) -> RequestContext:
    return RequestContext(
        tenant_id=TenantId(tenant_id),
        user_id=str(row["requested_by"]),
        roles=frozenset(Role(r) for r in row.get("requested_roles") or () if r in _ROLE_VALUES),
        acl_version=acl_version,
        corpus_id=str(row.get("corpus_id") or "default"),
        run_id=RunId(str(row["run_id"])),
        correlation_id=CorrelationId(
            str(row.get("correlation_id") or f"cid-{row['export_id']}")[:64]
        ),
    )


@router.post("/{export_id}/claim", response_model=ClaimAnswer, summary="Claim an export")
async def claim_export(
    request: Request, export_id: Annotated[str, Path(max_length=64)], body: ClaimBody
) -> ClaimAnswer:
    principal = _principal(request, _allowed(request))
    scoped = _scoped(_tenant_of(request), export_id=export_id)
    verdict = await get_adapter(request, "artifact_store").claim(
        tenant_id=scoped["tenant_id"],
        export_id=export_id,
        attempt=body.attempt,
        holder=principal.service_id,
    )
    if verdict == "unknown":
        raise NotFound("export not found", export_id=export_id)
    if verdict == "leased":
        raise RunClaimHeld("a live lease on this export is held", export_id=export_id)
    _log.info(
        "internal.export.claimed",
        export_id=export_id,
        service_id=principal.service_id,
        attempt=body.attempt,
        outcome=verdict,
    )
    return ClaimAnswer(
        claimed=verdict == "claimed",
        export_id=export_id,
        attempt=body.attempt,
        reason="already_settled" if verdict == "settled" else None,
    )


@router.get("/{export_id}/result", summary="The approved report to export, read as the requester")
async def read_export_result(
    request: Request, export_id: Annotated[str, Path(max_length=64)]
) -> dict[str, Any]:
    principal = _principal(request, _allowed(request))
    scoped = _scoped(_tenant_of(request), export_id=export_id)
    tenant_id = scoped["tenant_id"]
    row = await _snapshot(request, scoped, export_id)
    run_id = str(row["run_id"])
    run_filters = {"tenant_id": tenant_id, "run_id": run_id}

    review = await get_adapter(request, "run_repository").review_record(filters=run_filters)
    if review is None or review.decision != "approve":
        raise ReviewRequired("the run's review is not an approval", run_id=run_id)
    head = await get_adapter(request, "report_version_repository").head(filters=run_filters)
    if head is None:
        raise NotFound("no report version for this run", run_id=run_id)

    keep = set(exportable_section_ids(head))
    report = head.report.model_copy(
        update={"sections": tuple(s for s in head.report.sections if s.section_id in keep)}
    )
    acl_version = await _current_acl_version(request, tenant_id, str(row["acl_version"]))
    context = _requester_context(row, tenant_id, acl_version=acl_version)
    permissions = await _permissions(request, context, report)
    now = datetime.now(UTC)
    _log.info(
        "internal.export.result_read",
        export_id=export_id,
        run_id=run_id,
        service_id=principal.service_id,
        section_count=len(report.sections),
        result_count=len(permissions),
    )
    return {
        "report": report.model_dump(mode="json"),
        "validation": {
            # The API validated the stored report against its own `Report` model on read.
            "schema_id": "api-v1#Report",
            "valid": True,
            "error_count": 0,
            "validated_at": now.isoformat(),
        },
        "review": {
            "review_record_id": f"review-{run_id}"[:64],
            "decision": review.decision,
            "reviewer_id": review.reviewed_by or "unknown-reviewer",
            "decided_at": (review.reviewed_at or now).isoformat(),
        },
        "ctx": {
            "user_id": context.user_id,
            "roles": sorted(role.value for role in context.roles),
            "acl_version": context.acl_version,
            "corpus_id": context.corpus_id,
            "run_id": run_id,
            "correlation_id": str(context.correlation_id),
        },
        "permissions": permissions,
    }


async def _permissions(
    request: Request, context: RequestContext, report: Any
) -> list[dict[str, Any]]:
    """One answer per cited (document, version), from the API's own read path, AS the requester.

    An unreadable, frozen, quarantined or erased document answers `allowed: false`, which the
    worker treats as a refusal. Fails CLOSED: any other error is not caught and refuses the render.
    """
    from .documents.service import read_document
    from .policy import Action

    pairs = sorted(
        {
            (str(citation.document_id), str(citation.version_id))
            for section in report.sections
            for citation in section.citations
        }
    )
    repository = get_adapter(request, "document_repository")
    rights = getattr(request.app.state, "rights_repository", None)
    answers: list[dict[str, Any]] = []
    for document_id, version_id in pairs:
        try:
            await read_document(
                context,
                document_id,
                repository=repository,
                rights_repository=rights,
                action=Action.EXPORT_CREATE,
            )
            allowed = True
        except NotFound:
            allowed = False
        answers.append(
            {
                "document_id": document_id,
                "version_id": version_id,
                "allowed": allowed,
                "frozen": False,
            }
        )
    return answers


@router.put("/{export_id}/artifact", response_model=ArtifactAnswer, summary="Store the artefact")
async def put_export_artifact(
    request: Request, export_id: Annotated[str, Path(max_length=64)], body: ArtifactBody
) -> ArtifactAnswer:
    principal = _principal(request, _allowed(request))
    scoped = _scoped(_tenant_of(request), export_id=export_id)
    row = await _snapshot(request, scoped, export_id)
    if body.media_type not in MEDIA_TYPES.values():
        raise ValidationFailed("unknown media type", field="media_type")
    try:
        content = base64.b64decode(body.content_b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValidationFailed("content is not base64", field="content_b64") from None
    if len(content) > MAX_ARTIFACT_OCTETS:
        raise ValidationFailed("artefact exceeds the export cap", field="content_b64")
    content_hash = "sha256:" + hashlib.sha256(content).hexdigest()
    manifest = body.manifest
    if str(manifest.get("run_id")) != str(row["run_id"]) or str(manifest.get("tenant_id")) != str(
        scoped["tenant_id"]
    ):
        raise ValidationFailed("the manifest names another run or tenant", field="manifest")
    hashes = {
        str(artifact.get("content_hash"))
        for artifact in manifest.get("artifacts") or ()
        if isinstance(artifact, dict)
    }
    if content_hash not in hashes:
        # The audit record must describe these exact bytes.
        raise ValidationFailed("the manifest does not describe these bytes", field="manifest")
    manifest = {**manifest, "expires_at": _effective_expiry(manifest, row)}
    outcome = await get_adapter(request, "artifact_store").put_artifact(
        tenant_id=scoped["tenant_id"],
        export_id=export_id,
        manifest=manifest,
        content=content,
        media_type=body.media_type,
        byte_size=len(content),
        content_hash=content_hash,
    )
    if outcome == "unknown":
        raise NotFound("export not found", export_id=export_id)
    if outcome == "conflict":
        raise Conflict("a different artefact is already stored", export_id=export_id)
    _log.info(
        "internal.export.artifact_stored",
        export_id=export_id,
        service_id=principal.service_id,
        byte_count=len(content),
        outcome=outcome,
    )
    return ArtifactAnswer(stored=outcome == "stored")


def _effective_expiry(manifest: dict[str, Any], row: dict[str, Any]) -> str | None:
    """When the artefact actually stops existing: the row's `expires_at`, or the worker's if sooner.

    The worker leaves `expires_at` unset, while the row is purged at its own `expires_at`
    (`postgres.export_artifacts`). A manifest without it told the browser the download had no
    bound, and the surface fails closed on that, so the file was never offered. A worker value
    later than the row would promise a file the purge has already deleted.
    """
    stored = row.get("expires_at")
    claimed = manifest.get("expires_at")
    candidates = [stored] if isinstance(stored, datetime) else []
    if isinstance(claimed, str):
        try:
            parsed = datetime.fromisoformat(claimed)
        except ValueError:
            raise ValidationFailed("expires_at is not a timestamp", field="manifest") from None
        if parsed.tzinfo is None:
            # Timestamps are timezone-aware; a naive one cannot be compared with the row's.
            raise ValidationFailed("expires_at has no timezone", field="manifest")
        candidates.append(parsed)
    return min(candidates).isoformat() if candidates else None


@router.patch("/{export_id}", response_model=FinishAnswer, summary="Settle an export")
async def finish_export(
    request: Request, export_id: Annotated[str, Path(max_length=64)], body: FinishBody
) -> FinishAnswer:
    principal = _principal(request, _allowed(request))
    scoped = _scoped(_tenant_of(request), export_id=export_id)
    settled = await get_adapter(request, "artifact_store").finish(
        tenant_id=scoped["tenant_id"],
        export_id=export_id,
        failed=body.failed,
        failure_code=body.failure_code,
    )
    if not settled:
        raise NotFound("export not found", export_id=export_id)
    _log.info(
        "internal.export.settled",
        export_id=export_id,
        service_id=principal.service_id,
        status="failed" if body.failed else "succeeded",
        error_code=body.failure_code,
    )
    return FinishAnswer()


__all__ = ["MAX_ARTIFACT_OCTETS", "router"]

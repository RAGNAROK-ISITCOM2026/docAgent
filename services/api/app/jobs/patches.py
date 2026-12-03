"""The report patch: `POST /reports/{run_id}/patch`, `/restore`, and the version history.

This is where a human decision enters the record, so the four properties it has to have are taken
from the SHAPE of the vocabulary rather than from checks that could later be relaxed:

1. **A reviewer cannot invent a citation.** No request model in `schemas.py` has a `body` field or
   a `citations` field — the whole reviewer vocabulary is accept, reject and a catalogue key.
   `worker-agent/agents/editor.py` receives claims and never passages, so it cannot invent support
   either; between the two, every citation in the record traces to a claim that traces to a block.
   The moment a text field exists here, that property becomes a validator somebody can weaken.
2. **A rejected block stays in the record.** A decision never removes a section:
   `apply_patch` carries `report` across unchanged and only moves a `BlockDecisionState`. The
   artefact omits a rejected section (`excluded_from_export`); the record keeps it with its
   reason, its author and its timestamp, so "what did the reviewer turn down, and why" is
   answerable later.
3. **Every decision is attributable.** `decided_by` / `decided_at` are stamped from the
   `RequestContext` and are never read from the body — the same rule the `Activation.tenant_id`
   smell in handoff W6-1 asks for, applied before the field exists rather than after.
   `ReportVersion._attribution_required` refuses an unattributed patch or restore.
4. **Versions are append-only.** Patch and restore both write `head + 1`. A restore *copies* an
   earlier version forward; it never rewinds, so the version it supersedes stays readable. A
   `base_version` that is not the head is a `409 conflict` and not a merge: two reviewers deciding
   on different texts of one section must not have one silently overwrite the other.

**A patch is not a review verdict.** `POST /runs/{run_id}/review` remains the only place a run's
review is recorded, and accepting every block does not satisfy `assert_review_satisfied`.
Otherwise accepting blocks would become a way to discharge a review that policy imposed, which
CLAUDE.md section 2 forbids outright.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from docagent_shared import RequestContext
from fastapi import APIRouter, Depends, Request, status

from ..core.deps import ContextDep, IdempotencyKeyDep, get_adapter, get_idempotency_store
from ..core.logging import StructuredLogger
from ..errors import Conflict, NotFound, ValidationFailed
from ..policy import Action, Role, require_permission, require_roles
from ..realtime.authorization import authorize_subscribe
from ..realtime.ws_router import _run_access
from .idempotency import remember, replay_or_reserve
from .schemas import (
    BlockDecision,
    BlockDecisionState,
    Report,
    ReportHistory,
    ReportPatchRequest,
    ReportRestoreRequest,
    ReportVersion,
    ReportVersionOrigin,
    ReportVersionSummary,
)

router = APIRouter(tags=["reports"])
_log = StructuredLogger()

_PATCH_ROUTE = "POST /reports/{run_id}/patch"
_RESTORE_ROUTE = "POST /reports/{run_id}/restore"

# The roles that may decide on a block. An editor authors the report through a run; a reviewer
# decides on it. Both are legitimate here, which is why `Action.REPORT_PATCH` is granted to both
# and to `tenant_admin`, and to nobody else — `platform_admin` holds no content action at all.
_DECIDING_ROLES = (Role.REVIEWER, Role.EDITOR, Role.TENANT_ADMIN)


# --- the domain, as pure functions ---------------------------------------------------------------


def initial_version(report: Report, *, created_at: datetime) -> ReportVersion:
    """Version 1: what the run generated, with every section still undecided."""
    return ReportVersion(
        run_id=report.run_id,
        version=1,
        origin=ReportVersionOrigin.GENERATED,
        report=report,
        decisions=tuple(
            BlockDecisionState(section_id=section.section_id) for section in report.sections
        ),
        created_at=created_at,
    )


def apply_patch(
    current: ReportVersion,
    patch: ReportPatchRequest,
    *,
    decided_by: str,
    decided_at: datetime,
    patch_id: str,
) -> ReportVersion:
    """`current` + one patch -> the next version. `current` is never mutated.

    Refuses rather than ignores a decision about a section the report does not have: a silently
    dropped decision is a reviewer who believes they rejected something that is still in the
    export.
    """
    if patch.base_version != current.version:
        raise Conflict(
            "the report has moved on since this patch was composed",
            run_id=current.run_id,
            version=current.version,
        )

    known = {section.section_id for section in current.report.sections}
    unknown = sorted(item.section_id for item in patch.decisions if item.section_id not in known)
    if unknown:
        raise ValidationFailed(
            "a decision names a section this report does not contain",
            field="decisions.section_id",
            run_id=current.run_id,
            result_count=len(unknown),
        )

    decided = {item.section_id: item for item in patch.decisions}
    # Carry every prior state forward, then overwrite only what this patch decided. A section
    # absent from both keeps `pending`, so "not yet looked at" never reads as "accepted".
    standing = {state.section_id: state for state in current.decisions}
    next_decisions: list[BlockDecisionState] = []
    for section in current.report.sections:
        item = decided.get(section.section_id)
        if item is None:
            next_decisions.append(
                standing.get(section.section_id)
                or BlockDecisionState(section_id=section.section_id)
            )
            continue
        next_decisions.append(
            BlockDecisionState(
                section_id=section.section_id,
                decision=BlockDecision(item.decision),
                reason_key=item.reason_key,
                note=item.note,
                decided_by=decided_by,
                decided_at=decided_at,
            )
        )

    return ReportVersion(
        run_id=current.run_id,
        version=current.version + 1,
        origin=ReportVersionOrigin.PATCHED,
        # Unchanged, and that is the point: a decision is not an edit. Same sections, same
        # bodies, same citations — only the decision standing against them moves.
        report=current.report,
        decisions=tuple(next_decisions),
        created_at=decided_at,
        parent_version=current.version,
        decided_by=decided_by,
        reason_key=patch.reason_key,
        note=patch.note,
        patch_id=patch_id,
    )


def restore_version(
    head: ReportVersion,
    target: ReportVersion,
    request: ReportRestoreRequest,
    *,
    decided_by: str,
    decided_at: datetime,
    patch_id: str,
) -> ReportVersion:
    """Append a copy of `target` as `head + 1`. Never rewinds, so nothing leaves the record.

    The block-level `decided_by` values are copied as they stand rather than re-stamped: those
    decisions were made by whoever made them, at whatever time. The restore *act* is attributed
    on the version itself, which keeps two different facts — who decided this block, and who
    brought that decision back — from being flattened into one.
    """
    if target.run_id != head.run_id:
        raise ValidationFailed(
            "the restored version belongs to another run", field="target_version"
        )
    if request.target_version != target.version:
        raise ValidationFailed(
            "the stored version does not match the request", field="target_version"
        )
    if target.version >= head.version:
        raise ValidationFailed(
            "only an earlier version can be restored",
            field="target_version",
            version=target.version,
        )
    return ReportVersion(
        run_id=head.run_id,
        version=head.version + 1,
        origin=ReportVersionOrigin.RESTORED,
        report=target.report,
        decisions=target.decisions,
        created_at=decided_at,
        parent_version=head.version,
        restored_from=target.version,
        decided_by=decided_by,
        reason_key=request.reason_key,
        note=request.note,
        patch_id=patch_id,
    )


def summarise(version: ReportVersion) -> ReportVersionSummary:
    """A version without its bodies. The history list carries no document prose at all."""
    decisions = [state.decision for state in version.decisions]
    return ReportVersionSummary(
        version=version.version,
        origin=version.origin,
        created_at=version.created_at,
        parent_version=version.parent_version,
        restored_from=version.restored_from,
        decided_by=version.decided_by,
        reason_key=version.reason_key,
        accepted_count=decisions.count(BlockDecision.ACCEPTED),
        rejected_count=decisions.count(BlockDecision.REJECTED),
        pending_count=decisions.count(BlockDecision.PENDING),
    )


def exportable_section_ids(version: ReportVersion) -> tuple[str, ...]:
    """What an export may render: accepted and still-pending sections, never a rejected one.

    Offered to the export path (teammate E) so the rule lives in one place. A pending section is
    exportable because `generated` version 1 has every section pending and an unreviewed report is
    still exportable today; a rejected one never is.
    """
    rejected = set(version.rejected_section_ids)
    return tuple(
        section.section_id
        for section in version.report.sections
        if section.section_id not in rejected
    )


# --- the routes ----------------------------------------------------------------------------------


def _version_repository(request: Request) -> Any:
    return get_adapter(request, "report_version_repository")


async def _authorized_head(request: Request, context: RequestContext, run_id: str) -> Any:
    """ACL before the work, then the head version. Both, in that order, on every write."""
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)
    repository = _version_repository(request)
    head = await repository.head(filters={"tenant_id": str(context.tenant_id), "run_id": run_id})
    if head is None:
        raise NotFound("no report for this run", run_id=run_id)
    return access, head if isinstance(head, ReportVersion) else ReportVersion.model_validate(head)


def _assert_scoped(version: ReportVersion, *, run_id: str) -> ReportVersion:
    """Re-check on the result: the stored version must be the run that was authorized."""
    if version.run_id != run_id:
        raise NotFound("no report version for this run", run_id=run_id)
    return version


@router.post(
    "/reports/{run_id}/patch",
    status_code=status.HTTP_201_CREATED,
    response_model=ReportVersion,
    summary="Accept or reject report blocks; appends a new version",
)
async def patch_report(
    request: Request,
    context: ContextDep,
    run_id: str,
    body: ReportPatchRequest,
    idempotency_key: IdempotencyKeyDep,
    store: Annotated[Any, Depends(get_idempotency_store)],
) -> ReportVersion:
    # Role and permission before the work; the run ACL is re-evaluated inside `_authorized_head`
    # at the moment of the decision rather than at page load.
    require_roles(context, *_DECIDING_ROLES)
    require_permission(context, Action.REPORT_PATCH)

    # `note` is a reviewer's own words: part of the idempotency hash, never part of a log line.
    payload = {"run_id": run_id, **body.model_dump(mode="json", exclude_none=True)}
    replay = await replay_or_reserve(
        context,
        route=_PATCH_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        store=store,
    )
    if replay is not None:
        return ReportVersion.model_validate_json(replay.response_json)

    access, head = await _authorized_head(request, context, run_id)
    _assert_scoped(head, run_id=run_id)
    now = datetime.now(UTC)
    nextv = apply_patch(
        head,
        body,
        decided_by=context.user_id,
        decided_at=now,
        patch_id=f"patch-{uuid.uuid4().hex}",
    )
    await _version_repository(request).append(
        filters={"tenant_id": str(context.tenant_id), "run_id": run_id}, version=nextv
    )
    _log.info("reports.patch.recorded", **nextv.log_fields(), decision="recorded")
    await remember(
        context,
        route=_PATCH_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        response_json=nextv.model_dump_json(),
        status_code=status.HTTP_201_CREATED,
        now=now,
        store=store,
    )
    # A patch records block decisions and nothing else: the run's own review requirement is
    # untouched, and `review_required` is reported back so a client cannot mistake one for the
    # other.
    _log.info(
        "reports.patch.review_unchanged",
        run_id=run_id,
        requires_human_review=access.review_required,
    )
    return nextv


@router.post(
    "/reports/{run_id}/restore",
    status_code=status.HTTP_201_CREATED,
    response_model=ReportVersion,
    summary="Restore an earlier version by appending a copy of it",
)
async def restore_report(
    request: Request,
    context: ContextDep,
    run_id: str,
    body: ReportRestoreRequest,
    idempotency_key: IdempotencyKeyDep,
    store: Annotated[Any, Depends(get_idempotency_store)],
) -> ReportVersion:
    require_roles(context, *_DECIDING_ROLES)
    require_permission(context, Action.REPORT_PATCH)

    payload = {"run_id": run_id, **body.model_dump(mode="json", exclude_none=True)}
    replay = await replay_or_reserve(
        context,
        route=_RESTORE_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        store=store,
    )
    if replay is not None:
        return ReportVersion.model_validate_json(replay.response_json)

    _access, head = await _authorized_head(request, context, run_id)
    _assert_scoped(head, run_id=run_id)
    repository = _version_repository(request)
    stored = await repository.get(
        filters={"tenant_id": str(context.tenant_id), "run_id": run_id},
        version=body.target_version,
    )
    if stored is None:
        raise NotFound("no such report version", run_id=run_id, version=body.target_version)
    target = _assert_scoped(
        stored if isinstance(stored, ReportVersion) else ReportVersion.model_validate(stored),
        run_id=run_id,
    )

    now = datetime.now(UTC)
    nextv = restore_version(
        head,
        target,
        body,
        decided_by=context.user_id,
        decided_at=now,
        patch_id=f"restore-{uuid.uuid4().hex}",
    )
    await repository.append(
        filters={"tenant_id": str(context.tenant_id), "run_id": run_id}, version=nextv
    )
    _log.info("reports.restore.recorded", **nextv.log_fields(), decision="recorded")
    await remember(
        context,
        route=_RESTORE_ROUTE,
        client_key=idempotency_key,
        payload=payload,
        response_json=nextv.model_dump_json(),
        status_code=status.HTTP_201_CREATED,
        now=now,
        store=store,
    )
    return nextv


@router.get(
    "/reports/{run_id}/versions",
    response_model=ReportHistory,
    summary="The report's version history; no bodies",
)
async def list_versions(
    request: Request,
    context: ContextDep,
    run_id: str,
) -> ReportHistory:
    require_permission(context, Action.REPORT_READ)
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)
    rows = await _version_repository(request).list(
        filters={"tenant_id": str(context.tenant_id), "run_id": run_id}
    )
    versions = [
        _assert_scoped(
            row if isinstance(row, ReportVersion) else ReportVersion.model_validate(row),
            run_id=run_id,
        )
        for row in (rows or ())
    ]
    if not versions:
        raise NotFound("no report for this run", run_id=run_id)
    return ReportHistory(
        run_id=run_id,
        head=max(version.version for version in versions),
        items=tuple(summarise(version) for version in sorted(versions, key=lambda v: v.version)),
    )


@router.get(
    "/reports/{run_id}/versions/{version}",
    response_model=ReportVersion,
    summary="One version of the report, with the decisions standing against it",
)
async def read_version(
    request: Request,
    context: ContextDep,
    run_id: str,
    version: int,
) -> ReportVersion:
    require_permission(context, Action.REPORT_READ)
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)
    if version < 1:
        raise ValidationFailed("version is 1-based", field="version")
    stored = await _version_repository(request).get(
        filters={"tenant_id": str(context.tenant_id), "run_id": run_id}, version=version
    )
    if stored is None:
        raise NotFound("no such report version", run_id=run_id, version=version)
    return _assert_scoped(
        stored if isinstance(stored, ReportVersion) else ReportVersion.model_validate(stored),
        run_id=run_id,
    )


__all__ = [
    "apply_patch",
    "exportable_section_ids",
    "initial_version",
    "restore_version",
    "router",
    "summarise",
]

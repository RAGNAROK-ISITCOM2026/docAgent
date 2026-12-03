"""`GET /runs/{run_id}/findings`, `GET /runs/{run_id}/analysis`, `GET /documents/{id}/runs`.

Three run-scoped reads of state a worker produced. They own no business logic beyond
authorization: the Auditor writes findings (`worker-agent/agents/auditor.py`), the Analyzer writes
claims (`agents/analyzer.py`), and this plane decides who may see them and re-checks what came
back.

**Why findings are not gated behind a recorded review, where the report is.**
`api_v1.read_report` calls `assert_review_satisfied`, because the report is the deliverable and
policy may require a human to sign it off first. A finding is the *input* to that decision — the
reviewer reads the findings in order to review. Gating them the same way would make a required
review impossible to discharge, so `Action.FINDING_READ` and `Action.ANALYSIS_READ` exist
separately from `REPORT_READ` rather than as aliases of it.

**Why the analysis is run-scoped and not document-scoped.** `AnalyzerOutput` is produced inside a
run and stored against it; there is no per-document analysis anywhere, so a
`GET /documents/{id}/analysis` would have to synthesise one — which is the kind of second path
that quietly becomes a second source of truth. `GET /documents/{document_id}/runs` closes the gap
honestly: the caller resolves a document to its runs, then reads the analysis of the run it means,
and both steps are separately authorized.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Annotated, Any

from docagent_shared import RequestContext, TenantIsolationError
from fastapi import APIRouter, Depends, Query, Request

from ..core.deps import ContextDep, get_adapter
from ..core.logging import StructuredLogger
from ..errors import NotFound
from ..policy import Action, require_permission
from ..realtime.authorization import RunAccess, authorize_subscribe
from ..realtime.ws_router import _run_access
from .schemas import (
    Analysis,
    Finding,
    FindingCounts,
    FindingPage,
    FindingStatus,
    Severity,
)

router = APIRouter(tags=["runs"])
_log = StructuredLogger()

# A page bound, so one run with thousands of findings cannot be asked for in a single response on
# an 8 GB host. `le=` makes an over-large request a 422 a client can act on, rather than a page
# silently trimmed to a size the caller was never told about.
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


def _finding_repository(request: Request) -> Any:
    return get_adapter(request, "finding_repository")


def _analysis_repository(request: Request) -> Any:
    return get_adapter(request, "analysis_repository")


def _run_documents(request: Request) -> Any:
    return get_adapter(request, "run_documents")


def readable_document_ids(access: RunAccess) -> frozenset[str]:
    """The documents the pre-check actually authorized. The post-check compares against this."""
    return frozenset(record.resource_id for record in access.documents)


def assert_evidence_within(
    items: Sequence[Finding],
    *,
    access: RunAccess,
    run_id: str,
) -> None:
    """Re-check the result: every evidence location must name a document the caller may read.

    This **raises** rather than filtering, for the same reason `composition._recheck` does: a row
    that came back pointing outside the authorized set means the query's scope and the
    authorization disagree, and dropping it quietly would hide that while still having read it.
    A finding is also an accusation — silently removing the one whose evidence the caller cannot
    see would show a reviewer a partial case and present it as the whole one.
    """
    allowed = readable_document_ids(access)
    for item in items:
        outside = sum(1 for provenance in item.evidence if provenance.document_id not in allowed)
        if outside:
            _log.security(
                "runs.findings.evidence_outside_acl",
                run_id=run_id,
                tenant_id=access.tenant_id,
                finding_id=item.finding_id,
                reason_code="evidence_not_authorised",
                result_count=outside,
            )
            raise TenantIsolationError(
                "a finding cites a document outside the authorised set",
                tenant_id=access.tenant_id,
                reason_code="evidence_not_authorised",
                run_id=run_id,
            )


def count_findings(items: Sequence[Finding]) -> FindingCounts:
    """Counts for the Audit Center header. Derived here so no store can report a wrong total."""
    by_severity: dict[Severity, int] = dict.fromkeys(Severity, 0)
    closed = 0
    for item in items:
        by_severity[item.severity] += 1
        if item.is_closed:
            closed += 1
    return FindingCounts(
        total=len(items),
        open=len(items) - closed,
        closed=closed,
        info=by_severity[Severity.INFO],
        low=by_severity[Severity.LOW],
        medium=by_severity[Severity.MEDIUM],
        high=by_severity[Severity.HIGH],
        critical=by_severity[Severity.CRITICAL],
    )


def _page_of(page: Mapping[str, Any] | None) -> tuple[tuple[Finding, ...], str | None]:
    """The `finding_repository.list` port: a mapping with `items` and `next_cursor`.

    One shape, not three. An earlier draft accepted a tuple, a mapping and a bare sequence so the
    SQL adapter could pick — which is two untested branches and a port nobody has to agree with.
    The rows are validated here rather than trusted: a store is not trusted to have produced a
    wire shape, and `Finding` is where "evidence is mandatory" is enforced.
    """
    if page is None:
        return (), None
    cursor = page.get("next_cursor")
    rows = page.get("items") or ()
    return (
        tuple(row if isinstance(row, Finding) else Finding.model_validate(row) for row in rows),
        str(cursor) if cursor is not None else None,
    )


@router.get(
    "/runs/{run_id}/findings",
    response_model=FindingPage,
    summary="Findings raised about this run, with their evidence",
)
async def list_findings(
    request: Request,
    context: ContextDep,
    run_id: str,
    repository: Annotated[Any, Depends(_finding_repository)],
    # `Annotated[T, Query(...)] = default`, the shape `documents/router.py` and `jobs/router.py`
    # already use: the call sits in the annotation rather than in the default, so there is no
    # shared mutable default (ruff B008).
    severity: Annotated[Severity | None, Query()] = None,
    status: Annotated[FindingStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    cursor: Annotated[str | None, Query(max_length=128)] = None,
) -> FindingPage:
    require_permission(context, Action.FINDING_READ)
    # ACL before the read: every document behind the run must be readable by this caller.
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)

    page = await repository.list(
        filters={"tenant_id": str(context.tenant_id), "run_id": run_id},
        severity=severity.value if severity else None,
        status=status.value if status else None,
        limit=limit,
        cursor=cursor,
    )
    items, next_cursor = _page_of(page)

    # ACL again, on the result.
    assert_evidence_within(items, access=access, run_id=run_id)

    # A floor, never a ceiling: a stored finding that demands review keeps the flag up whatever
    # the run row says. Nothing on this path can lower it.
    requires_review = access.review_required or any(item.requires_human_review for item in items)
    _log.info(
        "runs.findings.read",
        run_id=run_id,
        result_count=len(items),
        requires_human_review=requires_review,
    )
    return FindingPage(
        run_id=run_id,
        items=items,
        counts=count_findings(items),
        requires_human_review=requires_review,
        next_cursor=next_cursor,
    )


@router.get(
    "/runs/{run_id}/analysis",
    response_model=Analysis,
    summary="The Analyzer's claims and coverage for this run",
)
async def read_analysis(
    request: Request,
    context: ContextDep,
    run_id: str,
    repository: Annotated[Any, Depends(_analysis_repository)],
) -> Analysis:
    require_permission(context, Action.ANALYSIS_READ)
    access = await _run_access(request.app, context, run_id)
    authorize_subscribe(context, access)

    stored = await repository.get(filters={"tenant_id": str(context.tenant_id), "run_id": run_id})
    if stored is None:
        raise NotFound("no analysis for this run", run_id=run_id)
    analysis = stored if isinstance(stored, Analysis) else Analysis.model_validate(stored)

    # ACL again: a claim's citations are provenance into the same documents the run read.
    allowed = readable_document_ids(access)
    for claim in analysis.claims:
        if any(citation.document_id not in allowed for citation in claim.citations):
            _log.security(
                "runs.analysis.citation_outside_acl",
                run_id=run_id,
                tenant_id=access.tenant_id,
                claim_id=claim.claim_id,
                reason_code="citation_not_authorised",
            )
            raise TenantIsolationError(
                "a claim cites a document outside the authorised set",
                tenant_id=access.tenant_id,
                reason_code="citation_not_authorised",
                run_id=run_id,
            )
    _log.info("runs.analysis.read", run_id=run_id, result_count=len(analysis.claims))
    return analysis


@router.get(
    "/documents/{document_id}/runs",
    response_model=list[str],
    tags=["documents"],
    summary="The runs that touched this document",
)
async def list_document_runs(
    request: Request,
    context: ContextDep,
    document_id: str,
    repository: Annotated[Any, Depends(_run_documents)],
) -> list[str]:
    """How a document-scoped surface reaches a run-scoped analysis, in two authorized reads.

    The document goes through the document read path first, so this cannot be used to discover
    that a document exists. Each returned run is then authorized again by
    `GET /runs/{run_id}/analysis` — this route returns identifiers and no run's content, so the
    second check is where data is actually released.
    """
    require_permission(context, Action.ANALYSIS_READ)
    await _assert_document_readable(request, context, document_id)
    run_ids = await repository.runs_for_document(
        tenant_id=str(context.tenant_id), document_id=document_id
    )
    return [str(run_id) for run_id in run_ids]


async def _assert_document_readable(
    request: Request, context: RequestContext, document_id: str
) -> None:
    """The document read path, reused rather than reimplemented.

    Imported inside the function because `documents.service` imports from `policy` and `privacy`;
    a module-level import here would put `jobs` into that cycle for one call.
    """
    from ..documents.service import read_document

    await read_document(
        context,
        document_id,
        repository=get_adapter(request, "document_repository"),
        rights_repository=get_adapter(request, "rights_repository"),
    )


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "assert_evidence_within",
    "count_findings",
    "readable_document_ids",
    "router",
]

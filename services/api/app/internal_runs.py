"""The two `/internal/v1` routes that carry document content for an agent run.

| route | port |
| --- | --- |
| `GET /internal/v1/runs/{run_id}/evidence-blocks` | `worker-agent` `InternalEvidenceBlocks` (lexical retrieval) |
| `PUT /internal/v1/runs/{run_id}/outputs` | `worker-agent` `orchestrator.ports.RunOutputPort` |

Kept apart from `internal_v1.py` because they are the only internal routes whose bodies are
content, and that changes what they must prove. The shapes are restated in `internal_v1.py`'s
docblock with the rest of the surface. Both use that module's trust checks (`_principal`,
`_tenant_of`, `_scoped`): peer on the worker network, `Remote-Service` in the agent allowlist,
the tenant only ever a WHERE clause.

**Evidence blocks are read AS THE RUN'S CALLER.** The route rebuilds the caller's context from
the stored command (user, roles, ACL version) and goes through `documents.service
.read_document_text`, the same ACL'd path the reader uses: permission, document read gate
(quarantine, erasure, restriction), tenant-scoped version read, object read, re-check. The
worker never names a document; the run does.

**Outputs are re-checked before they are stored.** Every citation must point at a document the
run named; a citation outside that set is refused (422), never stored. Storage is write-once:
a redelivered run whose report already exists is acknowledged and nothing is rewritten, so a
review already under way cannot be overwritten by a replay.

Nothing here logs content: counts, identifiers and codes only.
"""

from __future__ import annotations

import inspect
import re
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

from docagent_shared import CorrelationId, RequestContext, Role, RunId, TenantId
from fastapi import APIRouter, Path, Request, status
from pydantic import BaseModel, ConfigDict, Field

from .core.deps import get_adapter
from .core.logging import StructuredLogger
from .core.middleware import INTERNAL_PREFIX
from .documents import service as documents
from .errors import NotFound, StorageUnavailable, ValidationFailed
from .internal_v1 import _principal, _scoped, _tenant_of
from .jobs.patches import initial_version
from .jobs.schemas import Analysis, Finding, Report

router = APIRouter(prefix=INTERNAL_PREFIX, tags=["internal"], include_in_schema=False)
_log = StructuredLogger()

# A whole-document read, capped so one run cannot pull an unbounded body into a worker.
MAX_BLOCKS: Final = 5000
MAX_BLOCK_CHARS: Final = 20_000
_BLOCK_ID: Final = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_ROLE_VALUES: Final = frozenset(role.value for role in Role)


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EvidenceBlock(_Model):
    document_id: str
    version_id: str
    source_hash: str
    page_number: int = Field(ge=1)
    block_id: str
    text: str = Field(repr=False)  # document content: never logged
    sensitivity: str


class EvidenceBlocks(_Model):
    acl_version: str
    corpus_id: str
    rag_enabled: bool
    frozen: bool
    blocks: tuple[EvidenceBlock, ...]
    truncated: bool = False
    # Who may read the document, so the worker can label each indexed chunk with the same grant.
    # Pseudonymous principal ids and role names only, sorted so the answer is deterministic.
    acl_principals: tuple[str, ...] = ()
    acl_roles: tuple[str, ...] = ()


class RunOutputs(_Model):
    """`orchestrator.projection.project_outputs`, validated against the API's stored shapes."""

    outputs_version: Literal[1]
    workflow: Annotated[str, Field(max_length=64, pattern=r"^[a-z_]+$")]
    report: Report | None = None
    analysis: Analysis | None = None
    findings: tuple[Finding, ...] = Field(default=(), max_length=500)


class OutputsAccepted(_Model):
    accepted: Literal[True] = True
    # False on a redelivery whose outputs were already stored: acknowledged, not rewritten.
    stored: bool


async def _stored_command(request: Request, scoped: dict[str, Any], run_id: str) -> dict[str, Any]:
    stored = await get_adapter(request, "run_command_repository").get(filters=scoped)
    if stored is None:
        raise NotFound("run command not found", run_id=run_id)
    return dict(stored)


def _caller_context(stored: dict[str, Any], tenant_id: str, run_id: str) -> RequestContext:
    """The run's caller as recorded at creation. Roles outside the matrix are dropped, not kept."""
    user_id = str(stored.get("user_id") or "")
    if not user_id:
        # A command written before 0020 names no caller: no read can be authorised for it.
        raise NotFound("run command not found", run_id=run_id)
    return RequestContext(
        tenant_id=TenantId(tenant_id),
        user_id=user_id,
        roles=frozenset(Role(r) for r in stored.get("roles") or () if r in _ROLE_VALUES),
        acl_version=str(stored.get("acl_version") or "0"),
        corpus_id=str(stored.get("corpus_id") or "default"),
        run_id=RunId(run_id),
        correlation_id=CorrelationId(f"cid-run-{run_id}"[:64]),
    )


@router.get(
    "/runs/{run_id}/evidence-blocks",
    response_model=EvidenceBlocks,
    summary="The run's document blocks, read as the run's caller (worker-agent lexical retrieval)",
)
async def read_evidence_blocks(
    request: Request, run_id: Annotated[str, Path(max_length=64)]
) -> EvidenceBlocks:
    principal = _principal(request, request.app.state.settings.internal_agent_service_ids)
    scoped = _scoped(_tenant_of(request), run_id=run_id)
    stored = await _stored_command(request, scoped, run_id)
    document_ids = stored.get("document_ids") or []
    if not document_ids:
        raise NotFound("run names no document", run_id=run_id)
    document_id = str(document_ids[0])
    context = _caller_context(stored, scoped["tenant_id"], run_id)

    reader = getattr(request.app.state, "quarantine_writer", None)
    if reader is None:
        raise StorageUnavailable("object storage is not configured")
    repository = get_adapter(request, "document_repository")
    # The reader's own ACL'd path, as the caller: every gate the browser read passes, in order.
    version, payload = await documents.read_document_text(
        context,
        document_id,
        None,
        repository=repository,
        reader=reader,
        rights_repository=getattr(request.app.state, "rights_repository", None),
    )
    # The tenant off the server-built context (the same value), never re-read from the header.
    row = await repository.get(
        filters={"tenant_id": str(context.tenant_id), "document_id": document_id}
    )
    if row is None:
        raise NotFound("document not found", document_id=document_id)

    blocks, truncated = _project_blocks(
        payload,
        document_id=document_id,
        version_id=version.version_id,
        source_hash=version.content_hash,
        sensitivity=row.metadata.sensitivity.value,
    )
    _log.info(
        "internal.evidence_blocks.read",
        run_id=run_id,
        document_id=document_id,
        service_id=principal.service_id,
        result_count=len(blocks),
        truncated=truncated,
    )
    return EvidenceBlocks(
        acl_version=context.acl_version,
        corpus_id=str(stored.get("policy", {}).get("corpus_id") or context.corpus_id),
        rag_enabled=row.acl.rag_enabled,
        frozen=row.acl.frozen,
        blocks=tuple(blocks),
        truncated=truncated,
        acl_principals=tuple(sorted(row.acl.principals)),
        acl_roles=tuple(sorted(role.value for role in row.acl.roles_allowed)),
    )


def _project_blocks(
    payload: dict[str, Any],
    *,
    document_id: str,
    version_id: str,
    source_hash: str,
    sensitivity: str,
) -> tuple[list[EvidenceBlock], bool]:
    """IR pages -> citable blocks. A block without a citable id or text is dropped, never guessed."""
    blocks: list[EvidenceBlock] = []
    pages = payload.get("pages")
    for page in pages if isinstance(pages, list) else ():
        if not isinstance(page, dict):
            continue
        number = page.get("page_number")
        page_number = number if isinstance(number, int) and number >= 1 else 1
        raw_blocks = page.get("blocks")
        for block in raw_blocks if isinstance(raw_blocks, list) else ():
            if not isinstance(block, dict):
                continue
            block_id = str(block.get("block_id") or "")
            text = str(block.get("text") or "")
            if not _BLOCK_ID.match(block_id) or not text.strip():
                continue
            if len(blocks) >= MAX_BLOCKS:
                return blocks, True
            blocks.append(
                EvidenceBlock(
                    document_id=document_id,
                    version_id=version_id,
                    source_hash=source_hash,
                    page_number=page_number,
                    block_id=block_id,
                    text=text[:MAX_BLOCK_CHARS],
                    sensitivity=sensitivity,
                )
            )
    return blocks, False


@router.put(
    "/runs/{run_id}/outputs",
    response_model=OutputsAccepted,
    status_code=status.HTTP_200_OK,
    summary="The run's report, claims and findings (worker-agent RunOutputPort)",
)
async def store_run_outputs(
    request: Request, run_id: Annotated[str, Path(max_length=64)], body: RunOutputs
) -> OutputsAccepted:
    principal = _principal(request, request.app.state.settings.internal_agent_service_ids)
    tenant_id = _tenant_of(request)
    scoped = _scoped(tenant_id, run_id=run_id)
    stored = await _stored_command(request, scoped, run_id)
    _assert_outputs_belong_to_run(
        body, run_id=run_id, allowed=set(stored.get("document_ids") or ())
    )

    reports = get_adapter(request, "report_repository")
    if await reports.get(filters=scoped) is not None:
        _log.info("internal.run_outputs.duplicate", run_id=run_id, service_id=principal.service_id)
        return OutputsAccepted(stored=False)

    if body.report is not None:
        await _store_report(request, scoped, body.report)
    if body.analysis is not None:
        await _settle(
            get_adapter(request, "analysis_repository").add(scoped["tenant_id"], body.analysis)
        )
    if body.findings:
        await _settle(
            get_adapter(request, "finding_repository").add(
                scoped["tenant_id"], run_id, *body.findings
            )
        )
    _log.info(
        "internal.run_outputs.stored",
        run_id=run_id,
        service_id=principal.service_id,
        section_count=len(body.report.sections) if body.report else 0,
        claim_count=len(body.analysis.claims) if body.analysis else 0,
        finding_count=len(body.findings),
    )
    return OutputsAccepted(stored=True)


async def _store_report(request: Request, scoped: dict[str, Any], report: Report) -> None:
    """Version 1 of the report: written once, every section still undecided by a reviewer."""
    reports = get_adapter(request, "report_repository")
    add_version = getattr(reports, "add_version", None)
    if callable(add_version):
        # PostgreSQL: `report_versions` is the report store, version 1 is the generated one.
        await add_version(tenant_id=scoped["tenant_id"], run_id=report.run_id, report=report)
        return
    # In-memory stand-ins: the report store and the version store are two dicts.
    await _settle(reports.add(scoped["tenant_id"], report))
    versions = getattr(request.app.state, "report_version_repository", None)
    append = getattr(versions, "append", None)
    if callable(append):
        await append(filters=scoped, version=initial_version(report, created_at=datetime.now(UTC)))


async def _settle(result: Any) -> None:
    """The PostgreSQL writers are coroutines and the in-memory stand-ins are not; await either."""
    if inspect.isawaitable(result):
        await result


def _assert_outputs_belong_to_run(body: RunOutputs, *, run_id: str, allowed: set[str]) -> None:
    """Every output names this run and cites only the run's documents. Refused, never trimmed."""
    if body.report is not None and body.report.run_id != run_id:
        raise ValidationFailed("report names another run", field="report.run_id")
    if body.analysis is not None and body.analysis.run_id != run_id:
        raise ValidationFailed("analysis names another run", field="analysis.run_id")
    citations = [
        citation
        for section in (body.report.sections if body.report else ())
        for citation in section.citations
    ]
    citations += [
        c for claim in (body.analysis.claims if body.analysis else ()) for c in claim.citations
    ]
    citations += [c for finding in body.findings for c in finding.evidence]
    outside = sum(1 for citation in citations if citation.document_id not in allowed)
    if outside:
        _log.error(
            "internal.run_outputs.citation_outside_run",
            run_id=run_id,
            reason_code="citation_not_authorised",
            result_count=outside,
        )
        raise ValidationFailed("a citation points outside the run's documents", field="citations")


__all__ = ["router"]

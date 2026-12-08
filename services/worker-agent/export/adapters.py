"""The export worker's three ports over `/internal/v1/exports` (`api/app/internal_exports.py`).

| port | route |
| --- | --- |
| `ExportLedgerPort.claim`  | `POST  /exports/{export_id}/claim` |
| `ExportResultPort.fetch` + `ExportAclPort.permissions` | `GET /exports/{export_id}/result` |
| `ArtifactSinkPort.put`    | `PUT   /exports/{export_id}/artifact` |
| `ExportLedgerPort.finish` | `PATCH /exports/{export_id}` |
| `ExportSourcePort.fetch`  | `GET   /exports/{export_id}/source` (theme `original` only) |

The worker holds no database grant and no object-store credential: the API owns
`export_artifacts` and is the only writer. The result and the per-document permissions arrive in
one response, read AS the requester by the API, so the ACL answer cannot describe a different
report from the one rendered.

**Error direction.** A transport fault or a 5xx is transient: it surfaces as
`ExportResultUnavailable` / `ExportSinkUnavailable`, which the worker requeues. A 409 on the
result means the run's approval is gone: a verdict, refused as `ExportForbiddenError` (never
retried). A 409 on the artefact means different bytes are already stored: refused rather than
overwritten. On the source, a 404 means the requester may no longer read the document (a verdict,
`ExportForbiddenError`). A 409 is decided by its `reason_code`: a `source_*` reason (not a PDF,
Sensitive, not readable, too large, ambiguous) is `RendererUnavailableError` naming `classique`;
`review_required` is `ExportForbiddenError`; `export_not_leased` means this worker's lease is gone,
which is transient (requeue; the next claim answers "leased" or "settled"); any other 409 is
refused as a contract breach rather than guessed at.
Nothing from a response body reaches a log or an exception message.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import DocAgentError
from docagent_shared.ids import CorrelationId, RunId, TenantId
from docagent_shared.ports import LoggerPort
from docagent_shared.report import (
    RenderedSection,
    Report,
    ReportStructure,
    SectionKind,
    SectionSpec,
    SectionStatus,
)
from docagent_shared.subject import SubjectDomain, SubjectIntent

from orchestrator.adapters.internal_api import InternalApiClient
from orchestrator.errors import RunContractError, RunInputUnavailable

from .errors import ExportForbiddenError, RendererUnavailableError
from .jobs import ExportJobError, ExportResult, ExportResultUnavailable, ExportSinkUnavailable
from .manifest import ExportManifest, ReviewRecord, ValidationRecord
from .model import DEFAULT_THEME, ExportPermission, ExportTheme
from .renderers import RenderedArtifact, SourceDocument

_CONFLICT = 409
_NOT_FOUND = 404
# Mirrors `api/app/internal_export_source.py:MAX_SOURCE_OCTETS`. Checked again here on the bytes
# that arrived: the API's cap is the API's claim, and this container has a 320m limit.
MAX_SOURCE_OCTETS = 6 * 1024 * 1024


def _status_of(error: DocAgentError) -> int | None:
    status = error.details.get("status")
    return status if isinstance(status, int) else None


def _body(response: Any) -> Mapping[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        raise ExportResultUnavailable("internal api answered with no json") from None
    if not isinstance(payload, Mapping):
        raise ExportResultUnavailable("internal api answered with no object")
    return payload


def report_from_api(payload: Mapping[str, Any]) -> Report:
    """The API's flat `Report` -> the shared `Report` the export model renders.

    The structure is rebuilt from the sections the API sent, in their order, so the shared
    validators re-check the citation invariant on the worker side too: a supported section
    without a citation fails here, closed. `intent`, `domain`, `min_evidence` and `max_tokens` are
    planning facts the export never reads; they carry neutral values rather than invented ones.
    """
    sections = tuple(payload.get("sections") or ())
    specs = tuple(
        SectionSpec(
            section_id=str(section["section_id"]),
            kind=SectionKind(section["kind"]),
            title_key=str(section["title_key"]),
            required=bool(section.get("required", False)),
            min_evidence=0,
            max_tokens=1,
        )
        for section in sections
    )
    structure_id = str(payload["structure_id"])
    structure = ReportStructure(
        structure_id=structure_id,
        template_id=str(payload.get("template_id") or structure_id),
        sections=specs,
        intent=SubjectIntent.SUMMARIZE,
        domain=SubjectDomain.GENERAL,
        rationale_key="export.structure.from_report",
        adapted=tuple(payload.get("adapted") or ()),
    )
    rendered = tuple(
        RenderedSection(
            spec=spec,
            body=str(section.get("body") or ""),
            citations=tuple(section.get("citations") or ()),
            status=SectionStatus(section["status"]),
        )
        for spec, section in zip(specs, sections, strict=True)
    )
    return Report(
        structure=structure,
        sections=rendered,
        generated_at=payload["generated_at"],
        run_id=RunId(str(payload["run_id"])),
    )


def _context(tenant_id: TenantId, ctx: Mapping[str, Any]) -> RequestContext:
    known = {role.value for role in Role}
    return RequestContext(
        tenant_id=tenant_id,
        user_id=str(ctx["user_id"]),
        roles=frozenset(Role(role) for role in ctx.get("roles") or () if role in known),
        acl_version=str(ctx["acl_version"]),
        corpus_id=str(ctx["corpus_id"]),
        run_id=RunId(str(ctx["run_id"])),
        correlation_id=CorrelationId(str(ctx["correlation_id"])),
    )


class InternalExportSource:
    """`ExportResultPort` and `ExportAclPort` from one `GET /exports/{id}/result`.

    `permissions` answers from the response `fetch` just read, for the same run and tenant only.
    Asked about any other run, or before a fetch, it answers nothing, which `assert_export_allowed`
    refuses: fails CLOSED.
    """

    def __init__(self, client: InternalApiClient, *, logger: LoggerPort) -> None:
        self._client = client
        self._logger = logger
        self._held: tuple[str, str, tuple[ExportPermission, ...]] | None = None

    def fetch(
        self, result_ref: str, *, export_id: str, run_id: RunId, tenant_id: TenantId
    ) -> ExportResult:
        del result_ref  # the export id names the run on the API side; the ref is the message's
        self._held = None
        try:
            response = self._client.request(
                "GET", f"/exports/{export_id}/result", run_id=run_id, tenant_id=tenant_id
            )
        except RunInputUnavailable as exc:
            if _status_of(exc) == _CONFLICT:
                raise ExportForbiddenError(
                    "the run's approval no longer stands", stage="review", run_id=run_id
                ) from None
            raise ExportResultUnavailable("export result unavailable", **exc.details) from None
        except RunContractError as exc:
            raise ExportJobError(
                "internal api rejected the result request", **exc.details
            ) from None
        payload = _body(response)
        try:
            context = _context(tenant_id, payload["ctx"])
            result = ExportResult(
                report=report_from_api(payload["report"]),
                validation=ValidationRecord.model_validate(payload["validation"]),
                review=ReviewRecord.model_validate(payload["review"]),
                ctx=context,
            )
            permissions = tuple(
                ExportPermission.model_validate(item) for item in payload.get("permissions") or ()
            )
        except DocAgentError:
            raise
        except Exception as exc:  # noqa: BLE001 - a pydantic message quotes section text.
            raise ExportJobError(
                "export result broke its contract", error_class=type(exc).__name__
            ) from None
        if str(result.report.run_id) != str(run_id):
            raise ExportJobError("export result names another run", location="report.run_id")
        self._held = (str(tenant_id), str(run_id), permissions)
        return result

    def permissions(
        self, *, ctx: RequestContext, sources: Sequence[Any]
    ) -> Sequence[ExportPermission]:
        del sources  # the API answered for every cited version; the model indexes them itself
        if self._held is None:
            return ()
        tenant_id, run_id, permissions = self._held
        if tenant_id != str(ctx.tenant_id) or run_id != str(ctx.run_id):
            return ()
        return permissions


class InternalArtifactSink:
    """`ArtifactSinkPort`: the bytes and their manifest, in one PUT, never overwritten."""

    def __init__(self, client: InternalApiClient) -> None:
        self._client = client

    def put(
        self, manifest: ExportManifest, artifact: RenderedArtifact, *, ctx: RequestContext
    ) -> None:
        body = {
            "manifest": manifest.model_dump(mode="json"),
            "media_type": artifact.media_type,
            "content_b64": base64.b64encode(artifact.content).decode("ascii"),
        }
        try:
            self._client.request(
                "PUT",
                f"/exports/{manifest.export_id}/artifact",
                run_id=ctx.run_id,
                tenant_id=ctx.tenant_id,
                json=body,
            )
        except RunInputUnavailable as exc:
            if _status_of(exc) == _CONFLICT:
                raise ExportJobError(
                    "a different artefact is already stored", location="artifact"
                ) from None
            raise ExportSinkUnavailable("artifact store unavailable", **exc.details) from None
        except RunContractError as exc:
            raise ExportJobError("internal api rejected the artefact", **exc.details) from None


class InternalExportSourceDocument:
    """`ExportSourcePort`: the run's original PDF, read by the API as the requester.

    Integrity is re-checked here: the API names the sha256 of the bytes it read (the version's
    stored content hash), and bytes that do not match it are refused rather than rendered.
    """

    def __init__(self, client: InternalApiClient) -> None:
        self._client = client

    def fetch(self, *, export_id: str, run_id: RunId, tenant_id: TenantId) -> SourceDocument:
        try:
            response = self._client.request(
                "GET", f"/exports/{export_id}/source", run_id=run_id, tenant_id=tenant_id
            )
        except RunInputUnavailable as exc:
            raise _source_refusal(exc, run_id=run_id) from None
        except RunContractError as exc:
            raise ExportJobError(
                "internal api rejected the source request", **exc.details
            ) from None
        return _source_from(response)


def _source_refusal(exc: RunInputUnavailable, *, run_id: RunId) -> DocAgentError:
    """Classify a refused source read. Only codes cross: never a body, never a filename."""
    status = _status_of(exc)
    if status == _NOT_FOUND:
        return ExportForbiddenError(
            "the source document is not readable for the requester", stage="source", run_id=run_id
        )
    if status != _CONFLICT:
        return ExportResultUnavailable("export source unavailable", **exc.details)
    reason = str(exc.details.get("reason_code") or "")
    if reason.startswith("source_"):
        return RendererUnavailableError(
            "the source document cannot carry the original theme",
            theme=ExportTheme.ORIGINAL.value,
            reason=reason,
            available_alternative=DEFAULT_THEME.value,
        )
    if reason == "review_required":
        return ExportForbiddenError(
            "the run's approval no longer stands", stage="source", run_id=run_id
        )
    if reason == "export_not_leased":
        return ExportResultUnavailable("export lease not held for the source read", status=status)
    return ExportJobError("export source refused without a known reason", location="source")


def _source_from(response: Any) -> SourceDocument:
    content = bytes(response.content)
    if len(content) > MAX_SOURCE_OCTETS:
        raise RendererUnavailableError(
            "the source document exceeds the export cap",
            theme=ExportTheme.ORIGINAL.value,
            reason="source_too_large",
            available_alternative=DEFAULT_THEME.value,
        )
    headers = response.headers
    document_id = str(headers.get("x-document-id") or "")
    version_id = str(headers.get("x-version-id") or "")
    declared = str(headers.get("x-content-sha256") or "")
    if not document_id or not version_id or not declared:
        raise ExportJobError("export source answered without its identifiers", location="headers")
    if declared != "sha256:" + hashlib.sha256(content).hexdigest():
        # Transient by classification: a truncated transfer looks exactly like this.
        raise ExportResultUnavailable("export source failed its integrity check")
    return SourceDocument(document_id=document_id, version_id=version_id, content=content)


class InternalExportLedger:
    """`ExportLedgerPort`: claim and settle on the API's `export_artifacts` row."""

    def __init__(self, client: InternalApiClient, *, logger: LoggerPort) -> None:
        self._client = client
        self._logger = logger

    def claim(self, export_id: str, *, tenant_id: TenantId, attempt: int) -> bool:
        run_id = RunId(export_id)
        try:
            response = self._client.request(
                "POST",
                f"/exports/{export_id}/claim",
                run_id=run_id,
                tenant_id=tenant_id,
                json={"attempt": attempt},
            )
        except RunInputUnavailable as exc:
            if _status_of(exc) == 404:
                # The row is inserted BEFORE the message is published, so a 404 is an export
                # that was erased, expired or belongs to no such tenant: acknowledge, never run.
                self._logger.warn(
                    "export.claim_unknown", export_id=export_id, tenant_id=tenant_id, status=404
                )
                return False
            raise
        claimed = _body(response).get("claimed")
        if not isinstance(claimed, bool):
            # An unreadable verdict is transient: requeue rather than render on a guess.
            raise ExportResultUnavailable("ledger verdict unreadable")
        return claimed

    def finish(
        self, export_id: str, *, tenant_id: TenantId, failed: bool, failure_code: str | None
    ) -> None:
        self._client.request(
            "PATCH",
            f"/exports/{export_id}",
            run_id=RunId(export_id),
            tenant_id=tenant_id,
            json={"terminal": True, "failed": failed, "failure_code": failure_code},
        )


__all__ = [
    "MAX_SOURCE_OCTETS",
    "InternalArtifactSink",
    "InternalExportLedger",
    "InternalExportSource",
    "InternalExportSourceDocument",
    "report_from_api",
]

"""The export path end to end over HTTP: the public gate, the worker's internal routes, download.

* `POST /exports` refuses an unapproved run (409 `review_required`) and an export without
  citations (422), and a refusal leaves no export row behind.
* An accepted export polls as a retryable 409 until the worker settles it.
* `/internal/v1/exports` admits only the export worker's identity, scopes every call to the
  `X-Tenant-Id` tenant (another tenant's export is a 404), serves the head report minus rejected
  sections, stores the artefact once (same bytes acknowledged, different bytes refused), and
  refuses a manifest that does not describe the bytes it came with.
* The manifest a browser reads carries no requester and no capability field.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import Role, Sensitivity
from fastapi import FastAPI
from transport_harness import (
    AGENT_SERVICE,
    TENANT_A,
    TENANT_B,
    WORKER_PEER,
    build_app,
    edge_headers,
    make_client,
    seed_approved_run,
    worker_headers,
)

from app.core.identity import INITIAL_ACL_VERSION
from app.documents.schemas import Document, DocumentState, Provenance
from app.documents.service import DocumentRow
from app.jobs.patches import apply_patch, initial_version
from app.jobs.schemas import BlockPatch, Report, ReportPatchRequest, ReportSection
from app.policy.acl import AclRecord, ResourceState

EXPORT_SERVICE = "worker-export"
RUN = "run-1"
HASH = "sha256:" + "a" * 64
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
PDF = b"%PDF-1.4 rendered export bytes"


def _app() -> FastAPI:
    return build_app(internal_export_service_ids=(EXPORT_SERVICE,))


def _post_export(app: FastAPI, key: str = "export-1", **overrides: Any) -> Any:
    body: dict[str, Any] = {"run_id": RUN, "format": "pdf", **overrides}
    return make_client(app).post(
        "/api/v1/exports", json=body, headers=edge_headers(**{"Idempotency-Key": key})
    )


def _rows(app: FastAPI) -> dict[Any, Any]:
    return app.state.artifact_store._rows


def _seed_document(app: FastAPI) -> None:
    roles = frozenset({Role.EDITOR, Role.REVIEWER, Role.TENANT_ADMIN})
    row = DocumentRow(
        acl=AclRecord(
            resource_id="doc-1",
            tenant_id=TENANT_A,
            corpus_id="default",
            acl_version=INITIAL_ACL_VERSION,
            state=ResourceState.READY,
            sensitivity=Sensitivity.INTERNAL,
            roles_allowed=roles,
            rag_enabled=False,
        ),
        metadata=Document(
            document_id="doc-1",
            corpus_id="default",
            state=DocumentState.READY,
            sensitivity=Sensitivity.INTERNAL,
            content_hash=HASH,
            created_at=NOW,
            rag_enabled=False,
        ),
    )
    app.state.document_repository.add(
        {"tenant_id": TENANT_A, "document_id": "doc-1", "corpus_id": "default"}, row
    )


def _cite(document_id: str) -> Provenance:
    return Provenance(
        document_id=document_id, version_id="ver-1", source_hash=HASH, page_number=1, block_id="b1"
    )


def _seed_report(
    app: FastAPI, *, kept: tuple[Provenance, ...] = (), rejected: tuple[Provenance, ...] = ()
) -> None:
    """Version 2 of the run's report: `s2` rejected by the editor after generation."""
    report = Report(
        run_id=RUN,
        structure_id="subject_report",
        sections=(
            ReportSection(
                section_id="s1",
                kind="summary",
                title_key="report.section.summary",
                status="supported",
                citations=kept,
            ),
            ReportSection(
                section_id="s2",
                kind="risks",
                title_key="report.section.risks",
                status="supported",
                citations=rejected,
            ),
        ),
        generated_at=NOW,
    )
    head = apply_patch(
        initial_version(report, created_at=NOW),
        ReportPatchRequest(
            base_version=1,
            decisions=(
                BlockPatch(
                    section_id="s2", decision="rejected", reason_key="editor.section.rejected"
                ),
            ),
            reason_key="editor.patch.reason.saved",
        ),
        decided_by="user-1",
        decided_at=NOW,
        patch_id="patch-0123456789abcdef",
    )
    repository = app.state.report_version_repository
    scope = {"tenant_id": TENANT_A, "run_id": RUN}
    asyncio.run(repository.append(filters=scope, version=initial_version(report, created_at=NOW)))
    asyncio.run(repository.append(filters=scope, version=head))


def _accepted_export(app: FastAPI) -> str:
    seed_approved_run(app, RUN)
    response = _post_export(app)
    assert response.status_code == 202, response.text[:300]
    return str(response.json()["job_id"])


def _internal(
    app: FastAPI,
    method: str,
    path: str,
    *,
    tenant: str = TENANT_A,
    service: str = EXPORT_SERVICE,
    **kwargs: Any,
) -> Any:
    headers = worker_headers(service, **{"X-Tenant-Id": tenant})
    return make_client(app, peer=WORKER_PEER).request(method, path, headers=headers, **kwargs)


def _artifact_body(export_id: str, content: bytes = PDF, **manifest: Any) -> dict[str, Any]:
    content_hash = "sha256:" + hashlib.sha256(content).hexdigest()
    stored = {
        "manifest_id": f"manifest-{export_id}",
        "tenant_id": TENANT_A,
        "run_id": RUN,
        "format": "pdf",
        "manifest_of": "export.pdf",
        "requested_by_id": "someone@example.test",
        "requested_by_roles": ["editor"],
        "correlation_id": "cid-0123456789abcdef",
        "artifacts": [
            {
                "path": "export.pdf",
                "media_type": "application/pdf",
                "byte_size": len(content),
                "content_hash": content_hash,
            }
        ],
        "sources": [{"document_id": "doc-1", "version_id": "ver-1"}],
        "citations": [
            {
                "document_id": "doc-1",
                "version_id": "ver-1",
                "source_hash": HASH,
                "page_number": 1,
                "block_id": "p1-b1",
            }
        ],
        **manifest,
    }
    return {
        "manifest": stored,
        "media_type": "application/pdf",
        "content_b64": base64.b64encode(content).decode(),
    }


# ----------------------------------------------------------------------- the public gate


def test_an_unapproved_run_is_refused_and_leaves_no_export_row() -> None:
    app = _app()
    seed_approved_run(app, RUN, decision="request_changes")

    response = _post_export(app)

    assert response.status_code == 409, response.text[:300]
    assert response.json()["code"] == "review_required"
    assert _rows(app) == {}


def test_an_export_without_citations_is_refused_and_leaves_no_export_row() -> None:
    app = _app()
    seed_approved_run(app, RUN)

    response = _post_export(app, include_citations=False)

    assert response.status_code == 422, response.text[:300]
    assert response.json()["details"]["field"] == "include_citations"
    assert _rows(app) == {}


def test_an_accepted_export_records_its_requester_and_polls_as_retryable() -> None:
    app = _app()
    export_id = _accepted_export(app)

    row = _rows(app)[(TENANT_A, export_id)]
    assert (row["run_id"], row["requested_by"], row["state"]) == (RUN, "user-1", "queued")

    response = make_client(app).get(f"/api/v1/exports/{export_id}", headers=edge_headers())
    assert response.status_code == 409, response.text[:300]
    assert response.json()["retryable"] is True
    assert response.json()["details"]["reason_code"] == "export_pending"


# ----------------------------------------------------------------------- the internal routes


def test_only_the_export_worker_may_drive_an_export() -> None:
    app = _app()
    export_id = _accepted_export(app)

    response = _internal(
        app,
        "POST",
        f"/internal/v1/exports/{export_id}/claim",
        service=AGENT_SERVICE,
        json={"attempt": 1},
    )

    assert response.status_code == 403, response.text[:300]
    assert response.json()["details"]["reason_code"] == "service_not_allowed"


def test_another_tenants_export_is_not_found_on_every_internal_route() -> None:
    app = _app()
    export_id = _accepted_export(app)
    base = f"/internal/v1/exports/{export_id}"

    answers = [
        _internal(app, "POST", f"{base}/claim", tenant=TENANT_B, json={"attempt": 1}),
        _internal(app, "GET", f"{base}/result", tenant=TENANT_B),
        _internal(app, "PUT", f"{base}/artifact", tenant=TENANT_B, json=_artifact_body(export_id)),
        _internal(
            app,
            "PATCH",
            base,
            tenant=TENANT_B,
            json={"terminal": True, "failed": True, "failure_code": "export_failed"},
        ),
    ]

    assert [answer.status_code for answer in answers] == [404, 404, 404, 404]
    assert _rows(app)[(TENANT_A, export_id)]["state"] == "queued"


def test_a_live_lease_refuses_a_second_claim() -> None:
    app = _app()
    export_id = _accepted_export(app)
    path = f"/internal/v1/exports/{export_id}/claim"

    first = _internal(app, "POST", path, json={"attempt": 1})
    second = _internal(app, "POST", path, json={"attempt": 2})

    assert first.status_code == 200 and first.json()["claimed"] is True
    assert second.status_code == 423, second.text[:300]


def test_the_result_is_the_head_report_without_its_rejected_sections() -> None:
    app = _app()
    export_id = _accepted_export(app)
    _seed_report(app)

    response = _internal(app, "GET", f"/internal/v1/exports/{export_id}/result")

    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert [s["section_id"] for s in body["report"]["sections"]] == ["s1"]
    assert body["review"]["decision"] == "approve"
    assert body["ctx"]["user_id"] == "user-1"


def test_permissions_are_read_as_the_requester_for_the_kept_sections_only() -> None:
    app = _app()
    export_id = _accepted_export(app)
    _seed_document(app)
    # doc-1 is readable by the requester; doc-2 does not exist for them; doc-3 is cited only by
    # the rejected section, so it is not part of what is exported and is not asked about.
    _seed_report(app, kept=(_cite("doc-1"), _cite("doc-2")), rejected=(_cite("doc-3"),))

    response = _internal(app, "GET", f"/internal/v1/exports/{export_id}/result")

    assert response.status_code == 200, response.text[:300]
    answers = {p["document_id"]: p["allowed"] for p in response.json()["permissions"]}
    assert answers == {"doc-1": True, "doc-2": False}


def test_the_result_is_refused_when_the_approval_was_withdrawn_after_the_request() -> None:
    app = _app()
    export_id = _accepted_export(app)
    _seed_report(app)
    app.state.run_repository._reviews[(TENANT_A, RUN)] = "request_changes"

    response = _internal(app, "GET", f"/internal/v1/exports/{export_id}/result")

    assert response.status_code == 409, response.text[:300]
    assert response.json()["code"] == "review_required"


def test_a_manifest_that_does_not_describe_the_bytes_is_refused() -> None:
    app = _app()
    export_id = _accepted_export(app)
    body = _artifact_body(export_id)
    body["content_b64"] = base64.b64encode(b"other bytes").decode()

    response = _internal(app, "PUT", f"/internal/v1/exports/{export_id}/artifact", json=body)

    assert response.status_code == 422, response.text[:300]
    assert response.json()["details"]["field"] == "manifest"


@pytest.mark.parametrize(
    "spoil",
    [
        lambda body: body.update(media_type="text/html"),
        lambda body: body.update(content_b64="not base64!"),
        lambda body: body["manifest"].update(run_id="run-other"),
        lambda body: body["manifest"].update(expires_at="next tuesday"),
    ],
    ids=["media-type", "base64", "other-run", "expiry"],
)
def test_an_artefact_that_breaks_its_contract_is_refused_and_nothing_is_stored(
    spoil: Callable[[dict[str, Any]], None],
) -> None:
    app = _app()
    export_id = _accepted_export(app)
    body = _artifact_body(export_id)
    spoil(body)

    response = _internal(app, "PUT", f"/internal/v1/exports/{export_id}/artifact", json=body)

    assert response.status_code == 422, response.text[:300]
    assert _rows(app)[(TENANT_A, export_id)].get("content_hash") is None


def test_a_worker_expiry_later_than_the_row_is_capped_and_a_naive_one_refused() -> None:
    app = _app()
    export_id = _accepted_export(app)
    path = f"/internal/v1/exports/{export_id}/artifact"
    row_expiry = _rows(app)[(TENANT_A, export_id)]["expires_at"]

    naive = _internal(
        app, "PUT", path, json=_artifact_body(export_id, expires_at="2030-01-01T00:00:00")
    )
    later = _internal(
        app, "PUT", path, json=_artifact_body(export_id, expires_at="2099-01-01T00:00:00+00:00")
    )

    assert naive.status_code == 422, naive.text[:300]
    assert later.status_code == 200, later.text[:300]
    stored = _rows(app)[(TENANT_A, export_id)]["manifest"]
    assert stored["expires_at"] == row_expiry.isoformat()


def test_the_artefact_is_stored_once_and_never_overwritten() -> None:
    app = _app()
    export_id = _accepted_export(app)
    path = f"/internal/v1/exports/{export_id}/artifact"

    first = _internal(app, "PUT", path, json=_artifact_body(export_id))
    again = _internal(app, "PUT", path, json=_artifact_body(export_id))
    other = _internal(app, "PUT", path, json=_artifact_body(export_id, content=b"%PDF other"))

    assert (first.status_code, first.json()) == (200, {"stored": True})
    assert (again.status_code, again.json()) == (200, {"stored": False})
    assert other.status_code == 409, other.text[:300]


# ----------------------------------------------------------------------- the download side


def test_a_settled_export_serves_a_manifest_without_its_requester() -> None:
    app = _app()
    export_id = _accepted_export(app)
    _seed_document(app)
    base = f"/internal/v1/exports/{export_id}"
    assert _internal(app, "POST", f"{base}/claim", json={"attempt": 1}).status_code == 200
    assert (
        _internal(app, "PUT", f"{base}/artifact", json=_artifact_body(export_id)).status_code == 200
    )
    settled = _internal(app, "PATCH", base, json={"terminal": True, "failed": False})
    assert settled.status_code == 200, settled.text[:300]

    response = make_client(app).get(f"/api/v1/exports/{export_id}/manifest", headers=edge_headers())

    assert response.status_code == 200, response.text[:300]
    manifest = response.json()
    for private in ("requested_by_id", "requested_by_roles", "correlation_id", "citations"):
        assert private not in manifest
    assert "someone@example.test" not in response.text
    download = {k: v for k, v in manifest["download"].items() if k != "expires_at"}
    assert download == {"reference": export_id, "bound_user_id": "user-1", "revoked": False}
    assert manifest["sources"][0]["block_id"] == "p1-b1"
    # The worker leaves expires_at unset; the API stamps the row's own purge deadline, without
    # which the surface (correctly) refuses to offer an unbounded download.
    stored_expiry = _rows(app)[(TENANT_A, export_id)]["expires_at"].isoformat()
    assert manifest["expires_at"] == manifest["download"]["expires_at"] == stored_expiry


def test_a_failed_export_is_a_terminal_not_a_pending_answer() -> None:
    app = _app()
    export_id = _accepted_export(app)
    base = f"/internal/v1/exports/{export_id}"
    _internal(app, "POST", f"{base}/claim", json={"attempt": 1})
    _internal(
        app, "PATCH", base, json={"terminal": True, "failed": True, "failure_code": "export_failed"}
    )

    response = make_client(app).get(f"/api/v1/exports/{export_id}", headers=edge_headers())

    assert response.status_code == 409, response.text[:300]
    assert response.json()["code"] == "render_failed"
    assert response.json()["retryable"] is False

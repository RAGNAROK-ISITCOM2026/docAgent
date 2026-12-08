"""`GET /internal/v1/exports/{export_id}/source` over HTTP: the `original` theme's source read.

The worker has no storage credential, so this route is the only way an export reaches an upload's
bytes. What is pinned here is that it reads them exactly as strictly as the other export routes
read a report: only the export worker, only the `X-Tenant-Id` tenant, only an approved run, only
a document the requester may read now — before and after the read — and only a PDF.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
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
from app.documents.versions import VersionRecord
from app.errors import PayloadTooLarge
from app.jobs.patches import initial_version
from app.jobs.schemas import Report, ReportSection
from app.policy.acl import AclRecord, ResourceState

EXPORT_SERVICE = "worker-export"
RUN = "run-1"
DOC = f"doc-of-{RUN}"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
SOURCE = b"%PDF-1.7\n% a two-page original\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n not a pdf"


def _hash(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


class _Reader:
    """Stands in for `S3QuarantineWriter.read_original`; records the key it was asked for."""

    def __init__(self, content: bytes = SOURCE, *, oversize: bool = False) -> None:
        self.content = content
        self.oversize = oversize
        self.keys: list[tuple[str, str, str, int]] = []

    async def read_original(
        self, object_ref: str, *, tenant_id: str, expected_sha256: str, max_bytes: int
    ) -> bytes:
        self.keys.append((object_ref, tenant_id, expected_sha256, max_bytes))
        if self.oversize:
            raise PayloadTooLarge("stored original exceeds the read cap")
        return self.content


def _seed_document(
    app: FastAPI,
    *,
    content: bytes = SOURCE,
    state: DocumentState = DocumentState.READY,
    readable: bool = True,
    sensitivity: Sensitivity = Sensitivity.INTERNAL,
    frozen: bool = False,
    access_blocked: bool = False,
) -> None:
    roles = frozenset({Role.EDITOR, Role.REVIEWER, Role.TENANT_ADMIN}) if readable else frozenset()
    row = DocumentRow(
        acl=AclRecord(
            resource_id=DOC,
            tenant_id=TENANT_A,
            corpus_id="default",
            acl_version=INITIAL_ACL_VERSION,
            state=ResourceState(state.value),
            sensitivity=sensitivity,
            roles_allowed=roles,
            rag_enabled=False,
            frozen=frozen,
            access_blocked=access_blocked,
        ),
        metadata=Document(
            document_id=DOC,
            corpus_id="default",
            state=state,
            sensitivity=sensitivity,
            content_hash=_hash(content),
            created_at=NOW,
            rag_enabled=False,
        ),
    )
    repository = app.state.document_repository
    repository.add({"tenant_id": TENANT_A, "document_id": DOC, "corpus_id": "default"}, row)
    version = VersionRecord(
        document_id=DOC, version_id="ver-1", content_hash=_hash(content), created_at=NOW
    )
    repository._versions.append(
        ({"tenant_id": TENANT_A, "document_id": DOC, "version_id": "ver-1"}, version)
    )


def _seed_report(app: FastAPI, *, versions: tuple[str, ...] = ("ver-1",)) -> None:
    citations = tuple(
        Provenance(
            document_id=DOC,
            version_id=version,
            source_hash=_hash(SOURCE),
            page_number=1,
            block_id="b1",
        )
        for version in versions
    )
    report = Report(
        run_id=RUN,
        structure_id="subject_report",
        sections=(
            ReportSection(
                section_id="s1",
                kind="summary",
                title_key="report.section.summary",
                status="supported",
                citations=citations,
            ),
        ),
        generated_at=NOW,
    )
    asyncio.run(
        app.state.report_version_repository.append(
            filters={"tenant_id": TENANT_A, "run_id": RUN},
            version=initial_version(report, created_at=NOW),
        )
    )


def _ready(
    *,
    content: bytes = SOURCE,
    reader: _Reader | None = None,
    cited: tuple[str, ...] = ("ver-1",),
    claimed: bool = True,
    **document: Any,
) -> tuple[FastAPI, str, _Reader]:
    app = build_app(internal_export_service_ids=(EXPORT_SERVICE,))
    seed_approved_run(app, RUN)
    response = make_client(app).post(
        "/api/v1/exports",
        json={"run_id": RUN, "format": "pdf", "theme": "original"},
        headers=edge_headers(**{"Idempotency-Key": "export-source-1"}),
    )
    assert response.status_code == 202, response.text[:300]
    _seed_document(app, content=content, **document)
    _seed_report(app, versions=cited)
    held = reader if reader is not None else _Reader(content)
    app.state.quarantine_writer = held
    export_id = str(response.json()["job_id"])
    if claimed:
        # The source route serves only the worker holding the export's live lease.
        claim = make_client(app, peer=WORKER_PEER).post(
            f"/internal/v1/exports/{export_id}/claim",
            json={"attempt": 1},
            headers=worker_headers(EXPORT_SERVICE, **{"X-Tenant-Id": TENANT_A}),
        )
        assert claim.status_code == 200 and claim.json()["claimed"] is True, claim.text[:300]
    return app, export_id, held


def _get_source(
    app: FastAPI, export_id: str, *, tenant: str = TENANT_A, service: str = EXPORT_SERVICE
) -> Any:
    headers = worker_headers(service, **{"X-Tenant-Id": tenant})
    return make_client(app, peer=WORKER_PEER).get(
        f"/internal/v1/exports/{export_id}/source", headers=headers
    )


def test_the_source_pdf_is_served_with_its_identifiers_and_no_cache() -> None:
    app, export_id, reader = _ready()

    response = _get_source(app, export_id)

    assert response.status_code == 200, response.text[:300]
    assert response.content == SOURCE
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-document-id"] == DOC
    assert response.headers["x-version-id"] == "ver-1"
    assert response.headers["x-content-sha256"] == _hash(SOURCE)
    # Tenant-prefixed key, the version's own hash as the integrity check, and the export cap.
    assert reader.keys == [(f"{TENANT_A}/{DOC}/ver-1", TENANT_A, _hash(SOURCE), 6 * 1024 * 1024)]


def test_another_tenants_export_is_not_found_and_nothing_is_read() -> None:
    app, export_id, reader = _ready()

    response = _get_source(app, export_id, tenant=TENANT_B)

    assert response.status_code == 404, response.text[:300]
    assert reader.keys == []


def test_a_requester_the_acl_denies_gets_not_found_and_nothing_is_read() -> None:
    app, export_id, reader = _ready(readable=False)

    response = _get_source(app, export_id)

    assert response.status_code == 404, response.text[:300]
    assert reader.keys == []


def test_only_the_export_worker_may_read_a_source() -> None:
    app, export_id, reader = _ready()

    response = _get_source(app, export_id, service=AGENT_SERVICE)

    assert response.status_code == 403, response.text[:300]
    assert reader.keys == []


def test_an_image_upload_is_refused_as_not_a_pdf() -> None:
    app, export_id, _ = _ready(content=PNG)

    response = _get_source(app, export_id)

    assert response.status_code == 409, response.text[:300]
    assert response.json()["details"]["reason_code"] == "source_not_pdf"
    assert b"PNG" not in response.content


def test_a_document_not_yet_extracted_is_refused_before_any_read() -> None:
    app, export_id, reader = _ready(state=DocumentState.EXTRACTING)

    response = _get_source(app, export_id)

    assert response.status_code in (404, 409), response.text[:300]
    assert reader.keys == []


def test_an_oversized_source_is_a_refusal_not_a_retry() -> None:
    app, export_id, _ = _ready(reader=_Reader(oversize=True))

    response = _get_source(app, export_id)

    assert response.status_code == 409, response.text[:300]
    assert response.json()["details"]["reason_code"] == "source_too_large"
    assert response.json()["retryable"] is False


def test_no_storage_grant_is_storage_unavailable() -> None:
    app, export_id, _ = _ready()
    app.state.quarantine_writer = None

    response = _get_source(app, export_id)

    assert response.status_code == 503, response.text[:300]
    assert response.json()["code"] == "storage_unavailable"


def test_a_withdrawn_approval_refuses_the_source() -> None:
    app, export_id, reader = _ready()
    app.state.run_repository._reviews[(TENANT_A, RUN)] = "request_changes"

    response = _get_source(app, export_id)

    assert response.status_code == 409, response.text[:300]
    assert response.json()["code"] == "review_required"
    assert reader.keys == []


def test_a_report_citing_two_versions_is_refused_rather_than_picking_one() -> None:
    app, export_id, reader = _ready(cited=("ver-1", "ver-2"))

    response = _get_source(app, export_id)

    assert response.status_code == 409, response.text[:300]
    assert response.json()["details"]["reason_code"] == "source_ambiguous"
    assert reader.keys == []


def test_an_export_not_running_under_a_lease_is_refused_and_nothing_is_read() -> None:
    app, export_id, reader = _ready(claimed=False)

    response = _get_source(app, export_id)

    assert response.status_code == 409, response.text[:300]
    assert response.json()["details"]["reason_code"] == "export_not_leased"
    assert reader.keys == []


def test_a_lease_held_by_another_service_is_refused_and_nothing_is_read() -> None:
    app, export_id, reader = _ready()
    app.state.artifact_store._rows[(TENANT_A, export_id)]["lease_holder"] = "worker-other"

    response = _get_source(app, export_id)

    assert response.status_code == 409, response.text[:300]
    assert response.json()["details"]["reason_code"] == "export_not_leased"
    assert reader.keys == []


def test_a_sensitive_document_is_never_shipped_whole() -> None:
    app, export_id, reader = _ready(sensitivity=Sensitivity.SENSITIVE)

    response = _get_source(app, export_id)

    assert response.status_code == 409, response.text[:300]
    assert response.json()["details"]["reason_code"] == "source_sensitive"
    assert reader.keys == []


def test_an_art18_restricted_document_is_refused_and_nothing_is_read() -> None:
    app, export_id, reader = _ready(frozen=True)

    response = _get_source(app, export_id)

    assert response.status_code == 404, response.text[:300]
    assert reader.keys == []


def test_a_document_under_an_open_erasure_is_refused_and_nothing_is_read() -> None:
    app, export_id, reader = _ready(access_blocked=True)

    response = _get_source(app, export_id)

    assert response.status_code == 404, response.text[:300]
    assert reader.keys == []


def test_a_role_without_read_rights_is_not_found_rather_than_forbidden() -> None:
    app, export_id, reader = _ready()
    app.state.artifact_store._rows[(TENANT_A, export_id)]["requested_roles"] = []

    response = _get_source(app, export_id)

    assert response.status_code == 404, response.text[:300]
    assert reader.keys == []


def test_the_source_read_logs_no_bytes_digest_or_filename(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    app, export_id, _ = _ready()

    with caplog.at_level(logging.DEBUG):
        response = _get_source(app, export_id)

    assert response.status_code == 200, response.text[:300]
    emitted = caplog.text + "".join(capsys.readouterr())
    assert "internal.export.source_read" in emitted
    assert "a two-page original" not in emitted  # the bytes
    assert hashlib.sha256(SOURCE).hexdigest() not in emitted  # the digest
    assert "filename" not in emitted and ".pdf" not in emitted

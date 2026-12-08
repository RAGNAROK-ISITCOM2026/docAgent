"""`GET /documents/{id}/versions/{vid}/original` and the block positions in `/text` (contract 1.8.0).

Pinned: the original is served only to a reader the ACL admits, re-checked after the read; a
frozen, erasure-blocked, quarantined or foreign document is refused; a non-PDF is 409
`original_not_pdf`; the response is inline, uncached and nosniff; nothing about the bytes is
logged. `/text` carries `confidence` and `bbox` when the stored IR has them, and drops a
malformed box instead of failing.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import Role, Sensitivity
from fastapi import FastAPI
from transport_harness import TENANT_A, build_app, edge_headers, make_client

from app.core.identity import INITIAL_ACL_VERSION
from app.documents.schemas import Document, DocumentState
from app.documents.service import DocumentRow
from app.documents.versions import VersionRecord
from app.policy.acl import AclRecord, ResourceState
from app.privacy.schemas import RequestState, RightsKind

DOC = "doc-view"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
PDF = b"%PDF-1.7\n% CANARY-ORIGINAL-BYTES-7731\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n not a pdf"


def _hash(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


class _Reader:
    def __init__(self, content: bytes = PDF, *, ir: dict[str, Any] | None = None) -> None:
        self.content = content
        self.ir = ir or {}
        self.reads = 0
        self.during_read: Any = None

    async def read_original(self, object_ref: str, **kwargs: Any) -> bytes:
        self.reads += 1
        assert object_ref == f"{TENANT_A}/{DOC}/ver-1"
        assert kwargs["expected_sha256"] == _hash(self.content)
        if self.during_read is not None:
            self.during_read()
        return self.content

    async def read_document_json(self, object_ref: str, **kwargs: Any) -> dict[str, Any]:
        return {"tenant_id": TENANT_A, "document_id": DOC, **self.ir}


def _seed(
    app: FastAPI,
    *,
    content: bytes = PDF,
    roles: frozenset[Role] = frozenset({Role.READER}),
    state: DocumentState = DocumentState.READY,
    frozen: bool = False,
    access_blocked: bool = False,
    sensitivity: Sensitivity = Sensitivity.SENSITIVE,
) -> None:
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
    repository._rows = [entry for entry in repository._rows if entry[1].metadata.document_id != DOC]
    repository.add({"tenant_id": TENANT_A, "document_id": DOC, "corpus_id": "default"}, row)
    if not repository._versions:
        repository._versions.append(
            (
                {"tenant_id": TENANT_A, "document_id": DOC, "version_id": "ver-1"},
                VersionRecord(
                    document_id=DOC,
                    version_id="ver-1",
                    content_hash=_hash(content),
                    created_at=NOW,
                    ir_object_ref=f"{TENANT_A}/{DOC}/ver-1/ir.json",
                    ir_sha256="sha256:" + "c" * 64,
                ),
            )
        )


def _app(reader: _Reader | None = None, **seed: Any) -> tuple[FastAPI, _Reader]:
    app = build_app()
    held = reader or _Reader(seed.get("content", PDF))
    app.state.quarantine_writer = held
    _seed(app, **seed)
    return app, held


def _get(app: FastAPI, path: str = "original", **headers: str) -> Any:
    return make_client(app).get(
        f"/api/v1/documents/{DOC}/versions/ver-1/{path}",
        headers=edge_headers(groups="reader", **headers),
    )


# ------------------------------------------------------------------------ /original


def test_a_reader_gets_the_pdf_as_a_sandboxed_attachment_at_any_sensitivity() -> None:
    app, reader = _app()

    response = _get(app)

    assert response.status_code == 200, response.text[:300]
    assert response.content == PDF
    assert response.headers["content-type"] == "application/pdf"
    # Never rendered on our origin when opened directly: the viewer fetch()es the bytes.
    assert response.headers["content-disposition"] == "attachment"
    assert response.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert reader.reads == 1


def test_another_tenant_gets_not_found_and_nothing_is_read() -> None:
    app, reader = _app()
    response = make_client(app).get(
        f"/api/v1/documents/{DOC}/versions/ver-1/original", headers=edge_headers(user="user-b")
    )
    assert response.status_code == 404 and reader.reads == 0


@pytest.mark.parametrize(
    ("seed", "status", "code"),
    [
        ({"roles": frozenset()}, 404, None),
        ({"access_blocked": True}, 404, None),
        ({"state": DocumentState.QUARANTINED}, 404, None),
        ({"frozen": True}, 409, "document_restricted"),
        ({"state": DocumentState.SCANNING}, 404, None),
        ({"state": DocumentState.ERASED}, 404, None),
    ],
    ids=["acl-denied", "erasure-open", "quarantined", "frozen", "not-accepted", "erased"],
)
def test_a_document_the_reader_may_not_view_is_refused_before_any_read(
    seed: dict[str, Any], status: int, code: str | None
) -> None:
    app, reader = _app(**seed)

    response = _get(app)

    assert response.status_code == status, response.text[:300]
    if code:
        assert response.json()["details"]["reason_code"] == code
    assert reader.reads == 0


def test_a_non_pdf_original_is_refused() -> None:
    app, _ = _app(_Reader(PNG), content=PNG)
    response = _get(app)
    assert response.status_code == 409
    assert response.json()["details"]["reason_code"] == "original_not_pdf"
    assert b"PNG" not in response.content


def test_a_grant_revoked_during_the_read_is_caught_by_the_recheck() -> None:
    app, reader = _app()
    reader.during_read = lambda: _seed(app, roles=frozenset())
    response = _get(app)
    assert response.status_code == 404 and reader.reads == 1


def test_an_unknown_version_and_a_missing_store_are_refused() -> None:
    app, _ = _app()
    missing = make_client(app).get(
        f"/api/v1/documents/{DOC}/versions/ver-9/original", headers=edge_headers(groups="reader")
    )
    app.state.quarantine_writer = None
    no_store = _get(app)
    assert missing.status_code == 404
    assert no_store.status_code == 503


def test_the_original_read_logs_no_bytes_digest_or_filename(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    app, _ = _app()
    with caplog.at_level(logging.DEBUG):
        assert _get(app).status_code == 200
    emitted = caplog.text + "".join(capsys.readouterr())
    assert "document.original.read" in emitted
    assert "CANARY-ORIGINAL-BYTES" not in emitted
    assert hashlib.sha256(PDF).hexdigest() not in emitted
    assert "filename" not in emitted


# ------------------------------------------------------------------------ /text positions


def _text_blocks(blocks: list[dict[str, Any]], **page: Any) -> list[dict[str, Any]]:
    app, _ = _app(_Reader(ir={"pages": [{"page_number": 1, "blocks": blocks, **page}]}))
    response = _get(app, "text")
    assert response.status_code == 200, response.text[:300]
    return list(response.json()["pages"][0]["blocks"])


def test_text_blocks_carry_their_box_and_confidence_when_stored() -> None:
    [block] = _text_blocks(
        [
            {
                "block_id": "b1",
                "text": "hello",
                "kind": "paragraph",
                "confidence": 0.93,
                "bbox": {"x0": 0.1, "y0": 0.2, "x1": 0.5, "y1": 0.3},
            }
        ]
    )
    assert block["confidence"] == 0.93
    assert block["bbox"] == {"x0": 0.1, "y0": 0.2, "x1": 0.5, "y1": 0.3}
    assert block["kind"] == "paragraph"


def test_a_pixel_box_is_converted_with_the_page_size_it_was_measured_in() -> None:
    [block] = _text_blocks(
        [{"block_id": "b1", "text": "x", "bbox": {"x0": 100, "y0": 200, "x1": 500, "y1": 400}}],
        width=1000,
        height=2000,
    )
    assert block["bbox"] == {"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.2}


@pytest.mark.parametrize(
    "bad",
    [
        {"x0": 0.5, "y0": 0.2, "x1": 0.1, "y1": 0.3},
        {"x0": "0.1", "y0": 0.2, "x1": 0.5, "y1": 0.3},
        {"x0": 0.1, "y0": 0.2, "x1": 0.5},
        {"x0": 10, "y0": 20, "x1": 50, "y1": 30},
        {"x0": -0.1, "y0": 0.2, "x1": 0.5, "y1": 0.3},
        {"x0": True, "y0": 0.2, "x1": 0.5, "y1": 0.3},
        [0.1, 0.2, 0.5, 0.3],
    ],
    ids=["inverted", "string", "incomplete", "pixels-no-page-size", "negative", "bool", "list"],
)
def test_a_malformed_box_is_dropped_not_a_500(bad: Any) -> None:
    [block] = _text_blocks([{"block_id": "b1", "text": "x", "bbox": bad, "confidence": 7}])
    assert block["bbox"] is None and block["confidence"] is None


class _Rights:
    """A rights repository holding the open requests for one document (art. 17 / 18)."""

    def __init__(self) -> None:
        self.open: list[Any] = []

    def open_request(self, kind: RightsKind, *, access_blocked: bool = False) -> None:
        from types import SimpleNamespace

        self.open.append(
            SimpleNamespace(kind=kind, state=RequestState.OPEN, access_blocked=access_blocked)
        )

    async def list(self, *, filters: Any) -> list[Any]:
        return list(self.open)


def test_an_open_restriction_request_freezes_the_original() -> None:
    app, reader = _app()
    rights = _Rights()
    rights.open_request(RightsKind.RESTRICTION)
    app.state.rights_repository = rights

    response = _get(app)

    assert response.status_code == 409, response.text[:300]
    assert response.json()["details"]["reason_code"] == "document_restricted"
    assert reader.reads == 0


@pytest.mark.parametrize(
    ("kind", "blocked", "status"),
    [(RightsKind.RESTRICTION, False, 409), (RightsKind.ERASURE, True, 404)],
    ids=["freeze-during-read", "erasure-during-read"],
)
def test_a_request_opened_during_the_read_is_caught_by_the_recheck(
    kind: RightsKind, blocked: bool, status: int
) -> None:
    app, reader = _app()
    rights = _Rights()
    app.state.rights_repository = rights
    reader.during_read = lambda: rights.open_request(kind, access_blocked=blocked)

    response = _get(app)

    assert response.status_code == status, response.text[:300]
    assert reader.reads == 1
    assert b"CANARY" not in response.content

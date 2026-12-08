"""The content-bearing internal routes for an agent run, over HTTP on the mounted app.

* `GET /internal/v1/runs/{id}/command` serves exactly the worker's `RunInput` fields, with the
  LLM target resolved from the tenant's CURRENT activation (or a refusal code) and nothing
  server-side (document ids, caller) leaking into the envelope.
* `GET /internal/v1/runs/{id}/evidence-blocks` reads the document AS THE RUN'S CALLER, through
  the reader's ACL'd path, and is the same 404 for another tenant or an unreadable document.
* `PUT /internal/v1/runs/{id}/outputs` stores version 1 once, refuses a citation outside the
  run's documents, and acknowledges a redelivery without rewriting.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from docagent_shared import CorrelationId, RequestContext, Role, RunId, Sensitivity, TenantId
from fastapi import FastAPI
from transport_harness import (
    AGENT_SERVICE,
    TENANT_A,
    TENANT_B,
    WORKER_PEER,
    build_app,
    make_client,
    worker_headers,
)

from app.documents.schemas import Document, DocumentState
from app.documents.service import DocumentRow
from app.documents.versions import VersionRecord
from app.jobs.run_command import BASELINE_STEPS, DEFAULT_SUBJECT, build_run_command
from app.llm.modes import Activation, ProviderMode
from app.llm.registry import Capability, ModelEntry, ModelRegistry, TaskClass
from app.policy.acl import AclRecord, ResourceState

HASH = "sha256:" + "a" * 64
IR_HASH = "sha256:" + "b" * 64
QUESTION = "Quelle est la pénalité de retard ?"
PASSAGE = "Le contrat prévoit une pénalité de 500 euros par jour de retard."


class FakeIrReader:
    """`read_document_json` over one stored IR. Asserts the tenant prefix like the real one."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.reads = 0

    async def read_document_json(
        self, object_ref: str, *, tenant_id: str, expected_sha256: str | None
    ) -> dict[str, Any]:
        assert object_ref.startswith(f"{tenant_id}/")
        self.reads += 1
        return self.payload


def _context(roles: frozenset[Role] = frozenset({Role.READER})) -> RequestContext:
    return RequestContext(
        tenant_id=TenantId(TENANT_A),
        user_id="user-1",
        roles=roles,
        acl_version="1",
        corpus_id="corpus-1",
        run_id=RunId("run-1"),
        correlation_id=CorrelationId("cid-0123456789abcdef"),
    )


def _seed(
    app: FastAPI,
    *,
    roles: frozenset[Role] = frozenset({Role.READER}),
    principals: frozenset[str] = frozenset(),
    roles_allowed: frozenset[Role] = frozenset({Role.READER}),
) -> FakeIrReader:
    now = datetime.now(UTC)
    row = DocumentRow(
        acl=AclRecord(
            resource_id="doc-1",
            tenant_id=TENANT_A,
            corpus_id="corpus-1",
            acl_version="1",
            state=ResourceState.READY,
            sensitivity=Sensitivity.INTERNAL,
            principals=principals,
            roles_allowed=roles_allowed,
            rag_enabled=True,
        ),
        metadata=Document(
            document_id="doc-1",
            corpus_id="corpus-1",
            state=DocumentState.READY,
            sensitivity=Sensitivity.INTERNAL,
            content_hash=HASH,
            created_at=now,
            rag_enabled=True,
        ),
    )
    documents = app.state.document_repository
    documents.add({"tenant_id": TENANT_A, "document_id": "doc-1", "corpus_id": "corpus-1"}, row)
    documents._versions.append(
        (
            {"tenant_id": TENANT_A, "document_id": "doc-1", "version_id": "ver-1"},
            VersionRecord(
                document_id="doc-1",
                version_id="ver-1",
                content_hash=HASH,
                created_at=now,
                ir_object_ref=f"{TENANT_A}/doc-1/ver-1/ir.json",
                ir_sha256=IR_HASH,
            ),
        )
    )
    reader = FakeIrReader(
        {
            "tenant_id": TENANT_A,
            "document_id": "doc-1",
            "pages": [
                {
                    "page_number": 2,
                    "blocks": [
                        {"block_id": "p2-b1", "text": PASSAGE},
                        {"block_id": "bad id with spaces", "text": "dropped"},
                        {"block_id": "p2-b3", "text": "   "},
                    ],
                }
            ],
        }
    )
    app.state.quarantine_writer = reader
    command = build_run_command(
        _context(roles),
        subject=QUESTION,
        document_ids=["doc-1"],
        corpus_id="corpus-1",
        sensitivity=Sensitivity.INTERNAL,
        rag_enabled=True,
        legal_basis="contract",
        purpose="analysis",
    )
    app.state.run_command_repository.add(TENANT_A, "run-1", command)
    return reader


def _worker(app: FastAPI) -> Any:
    return make_client(app, peer=WORKER_PEER)


def _get(app: FastAPI, path: str, tenant: str = TENANT_A) -> Any:
    return _worker(app).get(path, headers=worker_headers(AGENT_SERVICE, **{"X-Tenant-Id": tenant}))


# ------------------------------------------------------------------------------- command


def test_the_command_serves_only_the_worker_fields_and_a_refusal_by_default() -> None:
    app = build_app()
    _seed(app)
    response = _get(app, "/internal/v1/runs/run-1/command")
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert set(body) == {
        "request",
        "policy",
        "plan",
        "roles",
        "acl_version",
        "llm",
        "llm_refusal_code",
    }
    assert body["llm"] is None
    assert body["llm_refusal_code"] == "platform_key_disabled"
    assert body["plan"]["workflow"] == "subject_report"
    assert body["plan"]["review_required"] is True
    assert body["policy"]["review_required"] is True
    assert "doc-1" not in response.text and "user-1" not in response.text


def _activate(app: FastAPI, **overrides: Any) -> None:
    activation = Activation(
        provider_id="anthropic",
        tenant_id=TENANT_A,
        mode=ProviderMode.PLATFORM_KEY,
        endpoint_url="https://api.anthropic.com",
        active=True,
        confirmed_by="user-admin",
        confirmed_at=datetime.now(UTC),
        displayed_text_hash="c" * 64,
        dpa_on_file=True,
        region="us",
    ).model_copy(update=overrides)
    import asyncio

    asyncio.run(app.state.provider_repository.save(activation))
    app.state.model_registry = ModelRegistry(
        (
            ModelEntry(
                provider_id="anthropic",
                model_id="claude-sonnet-5-5",
                version="2026-12-05",
                task_classes=frozenset({TaskClass.FAST}),
                capabilities=frozenset({Capability.CHAT, Capability.JSON_SCHEMA}),
                context_length=1_000_000,
                max_output_tokens=128_000,
            ),
        )
    )
    app.state.dns_resolver = lambda host: ["160.79.104.10"]


def test_an_activated_platform_key_yields_a_target_naming_a_key_reference_only() -> None:
    app = build_app(llm_platform_key_enabled=True, llm_max_output_tokens=8000)
    _seed(app)
    _activate(app)
    body = _get(app, "/internal/v1/runs/run-1/command").json()
    assert body["llm_refusal_code"] is None
    target = body["llm"]
    assert target["model_id"] == "claude-sonnet-5-5"
    assert target["mode"] == "C_platform_key"
    assert target["key_ref_name"] == "ANTHROPIC_API_KEY"
    assert target["max_output_tokens"] == 8000
    assert target["max_run_cost_micros"] == 2_000_000


def test_no_activation_is_a_refusal_never_another_provider() -> None:
    app = build_app(llm_platform_key_enabled=True)
    _seed(app)
    body = _get(app, "/internal/v1/runs/run-1/command").json()
    assert body["llm"] is None
    assert body["llm_refusal_code"] == "provider_not_activated"


def test_a_restricted_document_gets_no_llm() -> None:
    app = build_app(llm_platform_key_enabled=True)
    _seed(app)
    _activate(app)
    documents = app.state.document_repository
    keys, row = documents._rows[0]
    documents._rows[0] = (
        keys,
        DocumentRow(acl=row.acl.model_copy(update={"frozen": True}), metadata=row.metadata),
    )
    body = _get(app, "/internal/v1/runs/run-1/command").json()
    assert body["llm"] is None
    assert body["llm_refusal_code"] == "document_restricted"


# ---------------------------------------------------------------------- evidence blocks


def test_evidence_blocks_are_citable_and_drop_what_cannot_be_cited() -> None:
    app = build_app()
    reader = _seed(app)
    response = _get(app, "/internal/v1/runs/run-1/evidence-blocks")
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert body["acl_version"] == "1" and body["corpus_id"] == "corpus-1"
    assert body["rag_enabled"] is True and body["frozen"] is False
    assert body["acl_principals"] == [] and body["acl_roles"] == ["reader"]
    (block,) = body["blocks"]
    assert block == {
        "document_id": "doc-1",
        "version_id": "ver-1",
        "source_hash": HASH,
        "page_number": 2,
        "block_id": "p2-b1",
        "text": PASSAGE,
        "sensitivity": "internal",
    }
    assert reader.reads == 1


def test_evidence_blocks_carry_the_documents_grants_sorted() -> None:
    """The worker labels every indexed chunk with these, so they must be the row's own grants."""
    app = build_app()
    _seed(
        app,
        principals=frozenset({"user-9", "user-1"}),
        roles_allowed=frozenset({Role.REVIEWER, Role.EDITOR, Role.READER}),
    )
    response = _get(app, "/internal/v1/runs/run-1/evidence-blocks")
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert body["acl_principals"] == ["user-1", "user-9"]
    assert body["acl_roles"] == ["editor", "reader", "reviewer"]


def test_another_tenant_reads_no_blocks() -> None:
    app = build_app()
    reader = _seed(app)
    assert _get(app, "/internal/v1/runs/run-1/evidence-blocks", tenant=TENANT_B).status_code == 404
    assert reader.reads == 0


def test_a_caller_who_cannot_read_the_document_gets_no_blocks() -> None:
    app = build_app()
    reader = _seed(app, roles=frozenset({Role.AUDITOR}))
    response = _get(app, "/internal/v1/runs/run-1/evidence-blocks")
    assert response.status_code in (403, 404)
    assert reader.reads == 0


# ------------------------------------------------------------------------------- outputs


def _citation(document_id: str = "doc-1") -> dict[str, Any]:
    return {
        "document_id": document_id,
        "version_id": "ver-1",
        "source_hash": HASH,
        "page_number": 2,
        "block_id": "p2-b1",
    }


def _outputs(*, document_id: str = "doc-1", run_id: str = "run-1") -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    return {
        "outputs_version": 1,
        "workflow": "cited_analysis",
        "report": {
            "run_id": run_id,
            "structure_id": "struct-1",
            "template_id": "tpl-1",
            "adapted": [],
            "generated_at": now,
            "sections": [
                {
                    "section_id": "s1",
                    "kind": "findings",
                    "title_key": "report.section.findings",
                    "status": "supported",
                    "body": "Une pénalité de 500 euros par jour est prévue.",
                    "body_key": None,
                    "citations": [_citation(document_id)],
                }
            ],
        },
        "analysis": {
            "run_id": run_id,
            "claims": [
                {
                    "claim_id": "c1",
                    "field_key": "section.findings",
                    "support": "extracted",
                    "citations": [_citation(document_id)],
                    "confidence": 0.9,
                    "produced_by": "analyzer",
                    "statement": "500 euros par jour",
                }
            ],
            "coverage": {"requested": 1, "extracted": 1, "inferred": 0, "missing": 0},
            "language": "fr",
            "generated_at": now,
        },
        "findings": [],
    }


def _put(app: FastAPI, body: dict[str, Any]) -> Any:
    return _worker(app).put(
        "/internal/v1/runs/run-1/outputs",
        headers=worker_headers(AGENT_SERVICE, **{"X-Tenant-Id": TENANT_A}),
        json=body,
    )


def test_outputs_are_stored_once_as_version_one() -> None:
    app = build_app()
    _seed(app)
    first = _put(app, _outputs())
    assert first.status_code == 200, first.text[:300]
    assert first.json() == {"accepted": True, "stored": True}
    again = _put(app, _outputs())
    assert again.json() == {"accepted": True, "stored": False}

    import asyncio

    scope = {"tenant_id": TENANT_A, "run_id": "run-1"}
    report = asyncio.run(app.state.report_repository.get(filters=scope))
    assert report is not None and report.sections[0].citations[0].block_id == "p2-b1"
    head = asyncio.run(app.state.report_version_repository.head(filters=scope))
    assert head is not None and head.version == 1
    assert asyncio.run(app.state.analysis_repository.get(filters=scope)) is not None


def test_a_citation_outside_the_runs_documents_is_refused_not_stored() -> None:
    app = build_app()
    _seed(app)
    response = _put(app, _outputs(document_id="doc-other"))
    assert response.status_code == 422
    import asyncio

    scope = {"tenant_id": TENANT_A, "run_id": "run-1"}
    assert asyncio.run(app.state.report_repository.get(filters=scope)) is None


def test_a_section_key_with_an_underscore_is_stored() -> None:
    # The templates name sections `report.section.executive_summary`; refusing `_` 422'd every
    # real report at this route on 2026-12-08, so no run ever reached review.
    app = build_app()
    _seed(app)
    body = _outputs()
    section = body["report"]["sections"][0]
    section["title_key"] = "report.section.executive_summary"
    section["body_key"] = "report.section.missing_fields"
    response = _put(app, body)
    assert response.status_code == 200, response.text[:300]


def test_outputs_naming_another_run_are_refused() -> None:
    app = build_app()
    _seed(app)
    assert _put(app, _outputs(run_id="run-9")).status_code == 422


def test_the_default_subject_is_used_when_the_user_asked_nothing() -> None:
    command = build_run_command(
        _context(),
        subject="   ",
        document_ids=[],
        corpus_id="corpus-1",
        sensitivity=Sensitivity.SENSITIVE,
        rag_enabled=False,
        legal_basis=None,
        purpose=None,
    )
    assert command["request"]["subject_text"] == DEFAULT_SUBJECT
    assert tuple(command["plan"]["steps"]) == BASELINE_STEPS

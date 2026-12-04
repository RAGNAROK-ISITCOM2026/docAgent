"""The five new surfaces, over real HTTP, with data present.

`test_every_route_answers.py` proves each route resolves to a handler and that no adapter is
unwired, against empty stores. That is the wiring. This module is the behaviour: a findings page
that actually carries findings, an analysis whose claims survive validation, a patch that appends
a version and a restore that appends another, and an activation that can finally be read back.

The `run_access_provider` override is the same one `test_realtime_transport.py` uses and for the
same recorded reason: the wired `composition.default_run_access` returns `documents=()` because
`runs` cannot yet be joined to the documents a run touched, and `authorization._decide` denies on
an empty tuple. That is the correct fail-closed direction, and it means no run-scoped route can be
exercised through the provisional adapter at all.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from docagent_shared import Sensitivity
from factories import make_record
from transport_harness import TENANT_A, TENANT_B, build_app, edge_headers, make_client, run

from app.core.context import DEFAULT_CORPUS
from app.core.identity import INITIAL_ACL_VERSION
from app.documents.schemas import Document, DocumentState
from app.documents.service import DocumentRow
from app.jobs.patches import initial_version
from app.jobs.routing import JobKind, JobState
from app.jobs.schemas import (
    Analysis,
    AnalysisCoverage,
    Claim,
    ClaimSupport,
    DetectedBy,
    Finding,
    FindingStatus,
    FindingType,
    ProducedBy,
    Report,
    ReportSection,
    Run,
    RunState,
    SectionStatus,
    Severity,
)
from app.jobs.service import JobRecord
from app.llm.modes import Activation, ProviderMode
from app.policy.acl import ResourceState
from app.realtime.authorization import RunAccess

RUN_ID = "run-af-1"
DOC_ID = "doc-af-1"
NOW = datetime(2026, 12, 3, 18, 29, tzinfo=UTC)
HASH = "sha256:" + "a" * 64
IDEMPOTENT = {"Idempotency-Key": "af-key-1"}


def provenance(document_id: str = DOC_ID) -> dict[str, Any]:
    return {
        "document_id": document_id,
        "version_id": "ver-1",
        "source_hash": HASH,
        "page_number": 3,
        "block_id": "blk-7",
    }


def finding(
    finding_id: str,
    *,
    severity: Severity = Severity.HIGH,
    document_id: str = DOC_ID,
    requires_human_review: bool = False,
) -> Finding:
    return Finding(
        finding_id=finding_id,
        type=FindingType.INCONSISTENT_AMOUNT,
        severity=severity,
        status=FindingStatus.OPEN,
        summary_key="audit.finding.inconsistent_amount",
        evidence=(provenance(document_id),),
        confidence=0.8,
        detected_by=DetectedBy.AUDITOR,
        detected_at=NOW,
        requires_human_review=requires_human_review,
    )


def report_of(*section_ids: str) -> Report:
    return Report(
        run_id=RUN_ID,
        structure_id="struct-1",
        template_id="tmpl-1",
        sections=tuple(
            ReportSection(
                section_id=section_id,
                kind="findings",
                title_key="report.section.findings",
                status=SectionStatus.SUPPORTED,
                body=f"body of {section_id}",
                citations=(provenance(),),
            )
            for section_id in section_ids
        ),
        generated_at=NOW,
    )


def seeded_app(*, review_required: bool = False) -> Any:
    app = build_app()

    async def provide(context: Any, run_id: str) -> RunAccess | None:
        held = await app.state.run_repository.get(
            filters={"tenant_id": str(context.tenant_id), "run_id": run_id}
        )
        if held is None:
            return None
        return RunAccess(
            run_id=run_id,
            tenant_id=str(context.tenant_id),
            documents=(
                make_record(
                    resource_id=DOC_ID,
                    corpus_id=DEFAULT_CORPUS,
                    acl_version=INITIAL_ACL_VERSION,
                ),
            ),
            review_required=held.review_required,
            terminal=False,
        )

    app.state.run_access_provider = provide
    app.state.run_repository.add(
        TENANT_A, Run(run_id=RUN_ID, state=RunState.RUNNING, review_required=review_required)
    )
    return app


# --- GET /runs/{run_id}/findings ----------------------------------------------------------------


def test_the_findings_page_carries_evidence_severity_and_derived_counts() -> None:
    app = seeded_app()
    app.state.finding_repository.add(
        TENANT_A,
        RUN_ID,
        finding("f-crit", severity=Severity.CRITICAL),
        finding("f-low", severity=Severity.LOW),
    )

    response = make_client(app).get(f"/api/v1/runs/{RUN_ID}/findings", headers=edge_headers())

    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert [item["finding_id"] for item in body["items"]] == ["f-crit", "f-low"]
    assert body["counts"] == {
        "total": 2,
        "open": 2,
        "closed": 0,
        "info": 0,
        "low": 1,
        "medium": 0,
        "high": 0,
        "critical": 1,
    }
    # Evidence is what makes a finding contestable, so it must be on the wire.
    assert body["items"][0]["evidence"][0]["page_number"] == 3
    assert body["items"][0]["evidence"][0]["block_id"] == "blk-7"


def test_a_finding_demanding_review_raises_the_page_flag() -> None:
    """A floor, never a ceiling: the run row says no review is required and the finding wins."""
    app = seeded_app(review_required=False)
    app.state.finding_repository.add(TENANT_A, RUN_ID, finding("f-1", requires_human_review=True))

    body = make_client(app).get(f"/api/v1/runs/{RUN_ID}/findings", headers=edge_headers()).json()

    assert body["requires_human_review"] is True


def test_findings_are_readable_before_any_review_is_recorded() -> None:
    """The reviewer reads the findings in order to review; gating them would deadlock that."""
    app = seeded_app(review_required=True)
    app.state.finding_repository.add(TENANT_A, RUN_ID, finding("f-1"))
    client = make_client(app)

    findings = client.get(f"/api/v1/runs/{RUN_ID}/findings", headers=edge_headers())
    report = client.get(f"/api/v1/reports/{RUN_ID}", headers=edge_headers())

    assert findings.status_code == 200
    # The report, by contrast, stays behind `assert_review_satisfied`.
    assert report.status_code == 409, report.text[:200]
    assert report.json()["code"] == "review_required"


def test_a_finding_citing_an_unauthorised_document_is_refused_not_trimmed() -> None:
    app = seeded_app()
    app.state.finding_repository.add(
        TENANT_A, RUN_ID, finding("f-1"), finding("f-2", document_id="doc-elsewhere")
    )

    response = make_client(app).get(f"/api/v1/runs/{RUN_ID}/findings", headers=edge_headers())

    assert response.status_code == 403, response.text[:300]
    body = response.json()
    assert body["code"] == "tenant_isolation_violation"
    assert body["details"]["reason_code"] == "evidence_not_authorised"


def test_another_tenants_run_is_not_found_rather_than_empty() -> None:
    app = seeded_app()
    app.state.finding_repository.add(TENANT_A, RUN_ID, finding("f-1"))

    response = make_client(app).get(
        f"/api/v1/runs/{RUN_ID}/findings", headers=edge_headers(user="user-b")
    )

    assert response.status_code == 404, response.text[:200]


def test_a_reader_may_read_findings_and_an_auditor_may_not() -> None:
    """`auditor` reads the journals, not the content — `FINDING_READ` is a content action."""
    app = seeded_app()
    app.state.finding_repository.add(TENANT_A, RUN_ID, finding("f-1"))
    client = make_client(app)

    assert (
        client.get(
            f"/api/v1/runs/{RUN_ID}/findings", headers=edge_headers(groups="reader")
        ).status_code
        == 200
    )
    assert (
        client.get(
            f"/api/v1/runs/{RUN_ID}/findings", headers=edge_headers(groups="auditor")
        ).status_code
        == 403
    )


def test_an_over_large_page_is_refused_rather_than_trimmed_silently() -> None:
    app = seeded_app()
    response = make_client(app).get(
        f"/api/v1/runs/{RUN_ID}/findings?limit=5000", headers=edge_headers()
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"


# --- GET /runs/{run_id}/analysis and GET /documents/{id}/runs -----------------------------------


def test_the_analysis_carries_claims_with_their_three_way_support() -> None:
    app = seeded_app()
    app.state.analysis_repository.add(
        TENANT_A,
        Analysis(
            run_id=RUN_ID,
            claims=(
                Claim(
                    claim_id="c-1",
                    field_key="invoice.total",
                    support=ClaimSupport.EXTRACTED,
                    citations=(provenance(),),
                    confidence=0.9,
                    produced_by=ProducedBy.ANALYZER,
                    statement="total 1 234,00 EUR",
                ),
            ),
            coverage=AnalysisCoverage(requested=2, extracted=1, missing=1, pages_examined=4),
            generated_at=NOW,
        ),
    )

    body = make_client(app).get(f"/api/v1/runs/{RUN_ID}/analysis", headers=edge_headers()).json()

    assert body["claims"][0]["support"] == "extracted"
    assert body["coverage"]["requested"] == 2 and body["coverage"]["missing"] == 1


def test_an_analysis_citing_an_unauthorised_document_is_refused() -> None:
    app = seeded_app()
    app.state.analysis_repository.add(
        TENANT_A,
        Analysis(
            run_id=RUN_ID,
            claims=(
                Claim(
                    claim_id="c-1",
                    field_key="invoice.total",
                    support=ClaimSupport.EXTRACTED,
                    citations=(provenance("doc-elsewhere"),),
                    confidence=0.9,
                    produced_by=ProducedBy.ANALYZER,
                    statement="total",
                ),
            ),
            generated_at=NOW,
        ),
    )

    response = make_client(app).get(f"/api/v1/runs/{RUN_ID}/analysis", headers=edge_headers())

    assert response.status_code == 403
    assert response.json()["details"]["reason_code"] == "citation_not_authorised"


def test_a_run_with_no_analysis_is_not_found() -> None:
    app = seeded_app()
    response = make_client(app).get(f"/api/v1/runs/{RUN_ID}/analysis", headers=edge_headers())

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_an_unreadable_document_yields_no_run_list() -> None:
    """The document read path runs first, so this cannot be used to discover a document."""
    app = seeded_app()
    app.state.run_documents.add(TENANT_A, DOC_ID, RUN_ID)

    response = make_client(app).get(f"/api/v1/documents/{DOC_ID}/runs", headers=edge_headers())

    # No document row was seeded, so the read path answers 404 even though the index has a row.
    assert response.status_code == 404, response.text[:200]


def seed_document(app: Any, *, tenant_id: str = TENANT_A, **acl_overrides: Any) -> None:
    """One readable document, so the document -> runs -> analysis walk can be exercised.

    `tenant_id` and `acl_overrides` let a test seed the same row in another tenant, quarantined
    or ungranted, and compare its answer with a missing one.
    """
    app.state.document_repository.add(
        {
            "tenant_id": tenant_id,
            "document_id": DOC_ID,
            "corpus_id": DEFAULT_CORPUS,
            "state": DocumentState.READY.value,
        },
        DocumentRow(
            acl=make_record(
                resource_id=DOC_ID,
                tenant_id=tenant_id,
                corpus_id=DEFAULT_CORPUS,
                acl_version=INITIAL_ACL_VERSION,
                **acl_overrides,
            ),
            metadata=Document(
                document_id=DOC_ID,
                corpus_id=DEFAULT_CORPUS,
                state=DocumentState.READY,
                sensitivity=Sensitivity.INTERNAL,
                content_hash=HASH,
                created_at=NOW,
            ),
        ),
    )


def test_a_document_resolves_to_its_runs_and_from_there_to_the_analysis() -> None:
    """The honest replacement for `GET /documents/{id}/analysis`: two authorised reads."""
    app = seeded_app()
    seed_document(app)
    app.state.run_documents.add(TENANT_A, DOC_ID, RUN_ID)
    app.state.analysis_repository.add(
        TENANT_A,
        Analysis(
            run_id=RUN_ID,
            claims=(
                Claim(
                    claim_id="c-1",
                    field_key="contract.end_date",
                    support=ClaimSupport.INFERRED,
                    citations=(provenance(),),
                    confidence=0.6,
                    produced_by=ProducedBy.ANALYZER,
                    statement="ends at the close of the third year",
                    inference_basis="rule.term.rollover",
                ),
            ),
            coverage=AnalysisCoverage(requested=1, inferred=1),
            generated_at=NOW,
        ),
    )
    client = make_client(app)

    runs = client.get(f"/api/v1/documents/{DOC_ID}/runs", headers=edge_headers())
    assert runs.status_code == 200, runs.text[:300]
    assert runs.json() == [RUN_ID]

    analysis = client.get(f"/api/v1/runs/{runs.json()[0]}/analysis", headers=edge_headers()).json()
    # An inferred claim stays labelled inferred all the way to the browser: the three-way marker
    # is what stops the Analysis Center rendering a derivation as an extraction.
    assert analysis["claims"][0]["support"] == "inferred"
    assert analysis["claims"][0]["inference_basis"] == "rule.term.rollover"


def test_a_document_with_no_run_lists_nothing_rather_than_failing() -> None:
    app = seeded_app()
    seed_document(app)

    response = make_client(app).get(f"/api/v1/documents/{DOC_ID}/runs", headers=edge_headers())

    assert response.status_code == 200
    assert response.json() == []


# --- GET /jobs?document_id= : the document read gate comes first --------------------------------


def seed_job(app: Any, job_id: str = "job-af-1") -> None:
    run(
        app.state.job_repository.insert(
            JobRecord(
                job_id=job_id,
                tenant_id=TENANT_A,
                kind=JobKind.AGENT,
                state=JobState.FAILED,
                run_id=RUN_ID,
                attempt=1,
                created_at=NOW,
                document_id=DOC_ID,
                document_count=1,
            )
        )
    )


def _jobs_for_document(app: Any, document_id: str = DOC_ID, **headers: str) -> Any:
    return make_client(app).get(
        "/api/v1/jobs", params={"document_id": document_id}, headers=edge_headers(**headers)
    )


def test_listing_jobs_by_a_readable_document_still_lists_them() -> None:
    app = seeded_app()
    seed_document(app)
    seed_job(app)

    response = _jobs_for_document(app, groups="reader")

    assert response.status_code == 200, response.text[:300]
    assert [item["job_id"] for item in response.json()["items"]] == ["job-af-1"]


def test_listing_jobs_by_an_unreadable_document_is_the_same_404_as_a_missing_one() -> None:
    """`JOB_READ` alone let a reader probe a document it cannot read: existence, jobs, error codes.

    Quarantined, ungranted and missing must be indistinguishable, and no job may come back.
    """
    missing = _jobs_for_document(seeded_app(), document_id="doc-never-uploaded", groups="reader")
    assert missing.status_code == 404, missing.text[:200]

    for overrides in (
        {"state": ResourceState.QUARANTINED},
        {"principals": {"someone-else"}},
    ):
        app = seeded_app()
        seed_document(app, **overrides)
        seed_job(app)

        response = _jobs_for_document(app, groups="reader")

        assert response.status_code == 404, (overrides, response.text[:200])
        assert response.json()["code"] == missing.json()["code"] == "not_found"
        assert response.json()["message"] == missing.json()["message"]
        assert "job-af-1" not in response.text


def test_listing_jobs_by_another_tenants_document_is_not_found() -> None:
    app = seeded_app()
    seed_document(app, tenant_id=TENANT_B)
    seed_job(app)

    response = _jobs_for_document(app, groups="reader")

    assert response.status_code == 404, response.text[:200]
    assert "job-af-1" not in response.text


# --- POST /runs/{run_id}/review : the decision is the caller's ----------------------------------


def test_a_review_is_attributed_to_the_authenticated_caller() -> None:
    """It was attributed to `"unknown"`: no caller passed `reviewed_by` and the fallback hid it."""
    app = seeded_app(review_required=True)

    response = make_client(app).post(
        f"/api/v1/runs/{RUN_ID}/review",
        json={"decision": "approve", "reason_key": "review.ok"},
        headers=edge_headers(user="user-1", groups="reviewer"),
    )

    assert response.status_code == 200, response.text[:300]
    assert app.state.run_repository.reviewer_of(TENANT_A, RUN_ID) == "user-1"


# --- the report patch surface -------------------------------------------------------------------


def patched_app(*, review_required: bool = False) -> Any:
    app = seeded_app(review_required=review_required)
    app.state.report_version_repository.add(
        TENANT_A, initial_version(report_of("sec-1", "sec-2"), created_at=NOW)
    )
    return app


def patch_body(decision: str = "rejected", *, base: int = 1) -> dict[str, Any]:
    return {
        "base_version": base,
        "reason_key": "review.pass.first",
        "decisions": [
            {
                "section_id": "sec-1",
                "decision": decision,
                "reason_key": "review.section.unsupported",
            }
        ],
    }


def test_a_patch_appends_a_version_that_keeps_the_rejected_block() -> None:
    app = patched_app()

    response = make_client(app).post(
        f"/api/v1/reports/{RUN_ID}/patch",
        json=patch_body(),
        headers=edge_headers(**IDEMPOTENT),
    )

    assert response.status_code == 201, response.text[:400]
    body = response.json()
    assert (body["version"], body["parent_version"], body["origin"]) == (2, 1, "patched")
    assert [s["section_id"] for s in body["report"]["sections"]] == ["sec-1", "sec-2"]
    rejected = next(d for d in body["decisions"] if d["section_id"] == "sec-1")
    assert rejected["decision"] == "rejected"
    # Attributed from the request context, never from the body.
    assert rejected["decided_by"] == "user-1"
    assert body["decided_by"] == "user-1"


def test_a_patch_cannot_carry_a_body_or_a_citation() -> None:
    """`extra="forbid"`, so an attempt to author content is a 422 and not a silent drop."""
    app = patched_app()
    body = patch_body()
    body["decisions"][0]["body"] = "a sentence no claim supports"

    response = make_client(app).post(
        f"/api/v1/reports/{RUN_ID}/patch", json=body, headers=edge_headers(**IDEMPOTENT)
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"


def test_a_patch_does_not_discharge_a_required_review() -> None:
    """Accepting every block must not become a way to remove a review policy imposed."""
    app = patched_app(review_required=True)
    client = make_client(app)

    assert (
        client.post(
            f"/api/v1/reports/{RUN_ID}/patch",
            json=patch_body("accepted"),
            headers=edge_headers(**IDEMPOTENT),
        ).status_code
        == 201
    )
    report = client.get(f"/api/v1/reports/{RUN_ID}", headers=edge_headers())
    assert report.status_code == 409 and report.json()["code"] == "review_required"


def test_a_replayed_patch_returns_the_first_version_instead_of_appending_a_second() -> None:
    app = patched_app()
    client = make_client(app)
    headers = edge_headers(**IDEMPOTENT)

    first = client.post(f"/api/v1/reports/{RUN_ID}/patch", json=patch_body(), headers=headers)
    second = client.post(f"/api/v1/reports/{RUN_ID}/patch", json=patch_body(), headers=headers)

    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["version"] == second.json()["version"] == 2
    history = client.get(f"/api/v1/reports/{RUN_ID}/versions", headers=edge_headers()).json()
    assert history["head"] == 2


def test_a_patch_against_a_superseded_version_is_a_conflict() -> None:
    app = patched_app()
    client = make_client(app)
    client.post(
        f"/api/v1/reports/{RUN_ID}/patch",
        json=patch_body(),
        headers=edge_headers(**IDEMPOTENT),
    )

    stale = client.post(
        f"/api/v1/reports/{RUN_ID}/patch",
        json=patch_body("accepted", base=1),
        headers=edge_headers(**{"Idempotency-Key": "af-key-2"}),
    )

    assert stale.status_code == 409, stale.text[:300]
    assert stale.json()["code"] == "conflict"


def test_a_patch_needs_an_idempotency_key() -> None:
    app = patched_app()
    response = make_client(app).post(
        f"/api/v1/reports/{RUN_ID}/patch", json=patch_body(), headers=edge_headers()
    )

    assert response.status_code == 422
    assert response.json()["details"]["field"] == "Idempotency-Key"


def test_a_reader_cannot_patch_and_a_reviewer_can() -> None:
    app = patched_app()
    client = make_client(app)

    denied = client.post(
        f"/api/v1/reports/{RUN_ID}/patch",
        json=patch_body(),
        headers=edge_headers(groups="reader", **{"Idempotency-Key": "af-reader"}),
    )
    allowed = client.post(
        f"/api/v1/reports/{RUN_ID}/patch",
        json=patch_body(),
        headers=edge_headers(groups="reviewer", **{"Idempotency-Key": "af-reviewer"}),
    )

    assert denied.status_code == 403, denied.text[:200]
    assert allowed.status_code == 201, allowed.text[:300]


def test_a_restore_appends_a_copy_and_the_superseded_version_stays_readable() -> None:
    app = patched_app()
    client = make_client(app)
    client.post(
        f"/api/v1/reports/{RUN_ID}/patch",
        json=patch_body(),
        headers=edge_headers(**IDEMPOTENT),
    )

    restored = client.post(
        f"/api/v1/reports/{RUN_ID}/restore",
        json={"target_version": 1, "reason_key": "review.version.restored"},
        headers=edge_headers(**{"Idempotency-Key": "af-restore"}),
    )

    assert restored.status_code == 201, restored.text[:400]
    body = restored.json()
    assert (body["version"], body["restored_from"], body["origin"]) == (3, 1, "restored")
    # Version 2 still holds the rejection: a restore supersedes, it does not erase.
    superseded = client.get(f"/api/v1/reports/{RUN_ID}/versions/2", headers=edge_headers()).json()
    assert [d["decision"] for d in superseded["decisions"] if d["section_id"] == "sec-1"] == [
        "rejected"
    ]


def test_restoring_a_version_that_does_not_exist_is_not_found() -> None:
    app = patched_app()
    response = make_client(app).post(
        f"/api/v1/reports/{RUN_ID}/restore",
        json={"target_version": 9, "reason_key": "review.version.restored"},
        headers=edge_headers(**IDEMPOTENT),
    )

    assert response.status_code == 404


def test_the_history_lists_every_version_and_carries_no_body() -> None:
    app = patched_app()
    client = make_client(app)
    client.post(
        f"/api/v1/reports/{RUN_ID}/patch",
        json=patch_body(),
        headers=edge_headers(**IDEMPOTENT),
    )

    body = client.get(f"/api/v1/reports/{RUN_ID}/versions", headers=edge_headers()).json()

    assert body["head"] == 2
    assert [item["version"] for item in body["items"]] == [1, 2]
    assert [item["origin"] for item in body["items"]] == ["generated", "patched"]
    assert all("report" not in item for item in body["items"])
    assert body["items"][1]["rejected_count"] == 1


def test_a_run_with_no_report_has_no_history() -> None:
    app = seeded_app()
    response = make_client(app).get(f"/api/v1/reports/{RUN_ID}/versions", headers=edge_headers())

    assert response.status_code == 404


def test_version_zero_is_refused() -> None:
    app = patched_app()
    response = make_client(app).get(f"/api/v1/reports/{RUN_ID}/versions/0", headers=edge_headers())

    assert response.status_code == 422, response.text[:200]


# --- GET /admin/providers -----------------------------------------------------------------------


def activation(provider_id: str, *, tenant_id: str = TENANT_A, active: bool = True) -> Activation:
    return Activation(
        provider_id=provider_id,
        tenant_id=tenant_id,
        mode=ProviderMode.LOCAL,
        active=active,
        region="eu-west-1",
        retention_days=0,
    )


def test_an_activation_can_finally_be_read_back() -> None:
    """Handoff W6-3: the Admin page rendered "activation state not readable" without this."""
    app = build_app()
    run(app.state.provider_repository.save(activation("prov-a")))

    body = make_client(app).get("/api/v1/admin/providers", headers=edge_headers()).json()

    assert [item["provider_id"] for item in body] == ["prov-a"]
    assert body[0]["active"] is True
    assert body[0]["region"] == "eu-west-1"


def test_an_inactive_activation_is_listed_and_marked_rather_than_hidden() -> None:
    app = build_app()
    run(app.state.provider_repository.save(activation("prov-off", active=False)))

    body = make_client(app).get("/api/v1/admin/providers", headers=edge_headers()).json()

    assert body[0]["active"] is False


def test_a_tenant_sees_only_its_own_activations() -> None:
    app = build_app()
    run(app.state.provider_repository.save(activation("prov-a")))
    run(app.state.provider_repository.save(activation("prov-b", tenant_id="tenant-b")))

    client = make_client(app)
    mine = client.get("/api/v1/admin/providers", headers=edge_headers()).json()
    theirs = client.get("/api/v1/admin/providers", headers=edge_headers(user="user-b")).json()

    assert [item["provider_id"] for item in mine] == ["prov-a"]
    assert [item["provider_id"] for item in theirs] == ["prov-b"]


def test_a_tenant_with_no_activation_gets_an_empty_list_and_not_an_error() -> None:
    response = make_client(build_app()).get("/api/v1/admin/providers", headers=edge_headers())

    assert response.status_code == 200
    assert response.json() == []


def test_reading_one_activation_and_one_that_was_never_configured() -> None:
    app = build_app()
    run(app.state.provider_repository.save(activation("prov-a")))
    client = make_client(app)

    found = client.get("/api/v1/admin/providers/prov-a", headers=edge_headers())
    absent = client.get("/api/v1/admin/providers/prov-zzz", headers=edge_headers())

    assert found.status_code == 200 and found.json()["provider_id"] == "prov-a"
    assert absent.status_code == 404 and absent.json()["code"] == "not_found"


def test_the_provider_reads_need_tenant_admin() -> None:
    app = build_app()
    run(app.state.provider_repository.save(activation("prov-a")))
    client = make_client(app)

    assert (
        client.get("/api/v1/admin/providers", headers=edge_headers(groups="editor")).status_code
        == 403
    )
    assert (
        client.get(
            "/api/v1/admin/providers/prov-a", headers=edge_headers(groups="editor")
        ).status_code
        == 403
    )


def test_activating_a_provider_and_reading_it_back_is_one_round_trip() -> None:
    """The W6-3 user story end to end: activate, then answer "what is active?" for real."""
    client = make_client(build_app())

    activated = client.put(
        "/api/v1/admin/providers/prov-local",
        json={
            "provider_id": "prov-local",
            "tenant_id": "ignored-the-server-derives-it",
            "mode": "A_local",
            "region": "eu-west-1",
            "retention_days": 0,
        },
        headers=edge_headers(),
    )
    assert activated.status_code == 200, activated.text[:300]
    # The client-sent tenant is discarded and the context's is recorded instead (handoff W6-1).
    assert activated.json()["tenant_id"] == TENANT_A
    assert activated.json()["confirmed_by"] == "user-1"

    listed = client.get("/api/v1/admin/providers", headers=edge_headers()).json()
    assert [(item["provider_id"], item["active"]) for item in listed] == [("prov-local", True)]

    deactivated = client.delete("/api/v1/admin/providers/prov-local", headers=edge_headers())
    assert deactivated.status_code == 200 and deactivated.json()["active"] is False
    # Still listed after deactivation: the instruction that activated it stays auditable.
    after = client.get("/api/v1/admin/providers", headers=edge_headers()).json()
    assert [(item["provider_id"], item["active"]) for item in after] == [("prov-local", False)]


def test_deactivating_a_provider_that_was_never_activated_is_not_found() -> None:
    """It answered 500 before: `deactivate(None)` raised inside the handler."""
    response = make_client(build_app()).delete(
        "/api/v1/admin/providers/prov-never", headers=edge_headers()
    )

    assert response.status_code == 404, response.text[:200]
    assert response.json()["code"] == "not_found"


def test_no_activation_response_carries_anything_key_shaped() -> None:
    """`Activation` has no key field; this pins that the response cannot grow one."""
    app = build_app()
    run(app.state.provider_repository.save(activation("prov-a")))

    body = make_client(app).get("/api/v1/admin/providers", headers=edge_headers()).json()

    for forbidden in ("api_key", "key", "secret", "token", "credential"):
        assert forbidden not in body[0]

"""The headline flow, over the real lifespan and a real PostgreSQL server.

WHAT THIS MEASURED, AND WHY HALF OF IT IS NOT WHAT THE BRIEF EXPECTED
---------------------------------------------------------------------
The brief asks this module to prove that `POST /documents` "persists a document and a version
row". It does not, and that is the finding rather than a gap in the test:
`composition.wire()` registers `InMemoryDocumentRepository`, `InMemoryJobRepository`,
`InMemoryEventJournal` and `InMemoryIdempotencyStore` as **provisional** adapters. The route
therefore returns 202, the job is created, idempotency replays — and nothing reaches
`documents`. `wire()` says so itself in its log line (`composition.wired` with `missing=[...]`)
and refuses the whole set in production.

So this module asserts two different kinds of thing and keeps them visibly apart:

* **Behaviour that is real today.** Identity resolution through `memberships x users`, the corpus
  mapping through `corpus_document_types`, the readiness probes, the HTTP contract of the flow,
  idempotent replay, and the journal round-trip through `emit()` / `since`. All of these run
  production code; the first two run production SQL.
* **The store gap, pinned by equality** in `test_schema_and_adapters.py`, so that the day W2
  makes a repository real this suite goes red and these assertions have to be upgraded from "the
  response is right" to "the row is there". A test asserting the row today would simply be
  failing, which tells a reader nothing actionable; a test ignoring the gap would let it rot.

WHY THE FLOW NEEDS A CORPUS MAPPING, AND WHY THE ROUTE CANNOT PROVIDE ONE
-------------------------------------------------------------------------
Measured before this module was written: `POST /documents` answers
`409 corpus_blocked / no_legal_basis` on a fresh tenant, because the real
`CorpusDocumentTypeRepository` finds no row mapping the corpus to a document type. That is
CLAUDE.md section 4 working exactly as written — "No legal basis and purpose -> corpus blocked"
— and it is the first time it has been observed against a database rather than a dict.

The documented way to create that mapping is `PUT /api/v1/admin/corpora/{corpus_id}`, and it
**answers 500 for every caller against a real database**: it binds the forwarded pseudonym into
a `uuid` column. That is the second finding, pinned as a strict xfail below so it self-destructs
when fixed. The rest of the flow gets its mapping from `db_seed.mapped_corpus`, which writes the
same row the route would have — the alternative was a module that only ever tested a 409.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from db_harness import RecordingPublisher, edge_headers, run
from db_seed import Seeded, mapped_corpus
from docagent_shared import CorrelationId, RequestContext, Role, RunId, TenantId
from fastapi import FastAPI
from fastapi.testclient import TestClient

CORPUS = "corpus-main"
DOCUMENT_TYPE = "contract"


def _headers(seeded: Seeded, **extra: str) -> dict[str, str]:
    """Edge headers for tenant A's seeded principal.

    `Remote-User` is the pseudonymous `users.external_subject`, which is what
    `composition._TENANTS_FOR_PRINCIPAL` joins on. The tenant is never sent by the client: it is
    resolved server-side from the membership row, which is the property this makes observable.
    """
    return edge_headers(user=seeded.a.subject, **extra)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "DEFECT, owner W2/A (app/documents/corpora.py::configure_corpus). The route passes "
        "`actor_user_id=context.user_id` into `CorpusDocumentTypeRepository.configure`, whose "
        "`_UPSERT` binds $4 to the `uuid` column `configured_by_user_id`. But `context.user_id` "
        "is the forwarded PSEUDONYM from `Remote-User` (`users.external_subject`), not the "
        "internal `users.user_id` -- so asyncpg refuses the bind (`invalid UUID ...`) and "
        "`PUT /api/v1/admin/corpora/{corpus_id}` answers 500 for EVERY caller against a real "
        "database. A tenant therefore cannot configure a corpus, and with no corpus mapping "
        "`POST /documents` answers `corpus_blocked` -- so no document can be uploaded at all "
        "through the public API. Invisible until now because "
        "`transport_harness.FakeCorpusDocumentTypes` ignores the argument entirely. "
        "The fix is in `app/` and therefore not W7's to make: requested in handoff.md (W7-1). "
        "Either resolve the principal to `users.user_id` before the call, or make the column "
        "hold the pseudonym -- the first, since the column has an FK to `users`. strict=True so "
        "this turns red the moment it is fixed and this marker has to go."
    ),
)
def test_configuring_a_corpus_through_the_admin_route_works(
    client: TestClient, seeded: Seeded
) -> None:
    """The documented way a tenant makes a corpus uploadable. It does not work.

    Kept as an executable obligation rather than a note, and placed first in this module because
    everything below it depends on the mapping existing: the other tests get the row from
    `db_seed.mapped_corpus` instead, which writes the same row the route would have written.
    """
    response = client.put(
        f"/api/v1/admin/corpora/{CORPUS}",
        json={"document_type": DOCUMENT_TYPE},
        headers=_headers(seeded),
    )
    assert response.status_code == 200, response.text
    assert response.json()["document_type"] == DOCUMENT_TYPE


def test_the_lifespan_wires_against_the_real_database(client: TestClient) -> None:
    """`/readyz` runs `composition`'s own database probe, which is `pool.fetchval("SELECT 1")`.

    This is the smallest possible proof that the suite is not lying about its subject: the probe
    is production code, it needs a server, and `readyz` reports per-probe. Before this suite
    existed, nothing in the repository had ever executed it.
    """
    assert client.get("/healthz").status_code == 200
    response = client.get("/readyz")
    assert response.status_code == 200, response.text
    probes = {probe["name"]: probe for probe in response.json()["probes"]}
    assert probes["database"]["ok"] is True, probes["database"]
    assert probes["database"]["error_code"] is None


def test_the_tenant_comes_from_sql_and_not_from_the_caller(
    client: TestClient, seeded: Seeded
) -> None:
    """Identity resolution over `memberships x users`, which is where a tenant boundary begins.

    The client sends a pseudonymous principal and no tenant. The 200 proves the membership row
    was found by real SQL; a principal with no row is refused rather than given a default
    tenant, which is the assertion below it. `resolve_identity` has no fallback tenant by
    design — inventing one would cross the boundary this whole suite is about.
    """
    assert client.get("/api/v1/documents", headers=_headers(seeded)).status_code == 200

    refused = client.get(
        "/api/v1/documents", headers=edge_headers(user=f"{seeded.a.subject}-not-a-member")
    )
    assert refused.status_code in {401, 403}, refused.text
    # The response says nothing about which tenants exist.
    assert seeded.a.tenant_id not in refused.text


def test_an_unconfigured_corpus_blocks_the_upload(client: TestClient, seeded: Seeded) -> None:
    """CLAUDE.md section 4, observed against real SQL for the first time.

    `resolve_document_type` reads `corpus_document_types` — a REAL adapter — and an unmapped
    corpus raises `corpus_blocked`. The document type is what selects the legal basis, and it is
    resolved server-side precisely so the party being constrained cannot supply it.
    """
    response = client.post(
        "/api/v1/documents",
        files={"file": ("u.bin", b"%PDF-1.7 synthetic fixture", "application/pdf")},
        data={"corpus_id": "corpus-never-configured"},
        headers=_headers(seeded, **{"Idempotency-Key": "it-unconfigured-corpus"}),
    )
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "corpus_blocked"
    assert body["details"]["reason_code"] == "no_legal_basis"
    assert not body["retryable"]


def test_the_upload_flow_answers_and_holds_its_ocr_job(
    client: TestClient, app: FastAPI, seeded: Seeded
) -> None:
    """Configure -> upload -> list -> versions, with the quarantine gate deciding the outcome.

    The document comes back `quarantined` and the OCR job is recorded but NOT published, because
    this stack has no antivirus scanner (`composition` logs `antivirus_unavailable` and registers
    `scanner=None`) and no legal basis is registered for the document type. Both are fail-closed
    paths and both are correct: CLAUDE.md section 4 says an unavailable antivirus leaves the
    document in quarantine, and the route publishes only what the gate released.

    So the assertion is not "the happy path works" — it is "the refusal is the documented one and
    nothing was enqueued". An integration test that had to disable the antivirus gate to go green
    would be testing a configuration nobody ships.
    """
    with mapped_corpus(seeded, corpus_id=CORPUS, document_type=DOCUMENT_TYPE):
        response = client.post(
            "/api/v1/documents",
            files={"file": ("u.bin", b"%PDF-1.7 synthetic fixture", "application/pdf")},
            data={"corpus_id": CORPUS},
            headers=_headers(seeded, **{"Idempotency-Key": "it-upload-1"}),
        )
    assert response.status_code == 202, response.text
    accepted = response.json()
    assert accepted["state"] == "quarantined"
    assert accepted["document_id"].startswith("doc-")
    assert accepted["version_id"].startswith("v-")
    assert accepted["job_id"].startswith("job-")

    publisher = app.state.publisher
    assert isinstance(publisher, RecordingPublisher)
    assert publisher.published == [], (
        "a quarantined document's OCR job must stay unpublished; the gate released it instead"
    )

    listed = client.get("/api/v1/documents", headers=_headers(seeded))
    assert listed.status_code == 200, listed.text
    # The uploader is the only principal on a new document, and a quarantined document is not
    # readable, so the page is empty. Asserted rather than assumed: a quarantined document
    # appearing in a list would be the ACL predicate ignoring resource state.
    assert listed.json()["items"] == []

    versions = client.get(
        f"/api/v1/documents/{accepted['document_id']}/versions", headers=_headers(seeded)
    )
    assert versions.status_code == 404, (
        "a quarantined document must not expose its versions; "
        f"got {versions.status_code}: {versions.text}"
    )


def test_a_retried_upload_replays_instead_of_creating_a_second_document(
    client: TestClient, seeded: Seeded
) -> None:
    """`replay_or_reserve` / `remember` through whatever store `wire()` registered.

    The store is `InMemoryIdempotencyStore` today — `test_schema_and_adapters.py` pins that — so
    this proves the ROUTE is idempotent, not yet that the record survives a restart. Both matter
    and they fail differently: a route that forgets the key duplicates on the first retry, and a
    process-local store duplicates on the first restart or the second replica. The second is why
    `idempotency_records` exists in migration 0009.
    """
    files = {"file": ("u.bin", b"%PDF-1.7 synthetic fixture", "application/pdf")}
    data = {"corpus_id": CORPUS}
    headers = _headers(seeded, **{"Idempotency-Key": "it-upload-replay"})

    with mapped_corpus(seeded, corpus_id=CORPUS, document_type=DOCUMENT_TYPE):
        first = client.post("/api/v1/documents", files=files, data=data, headers=headers)
        second = client.post("/api/v1/documents", files=files, data=data, headers=headers)
    assert first.status_code == 202 and second.status_code == 202, (first.text, second.text)
    assert first.json() == second.json(), (
        "the retry produced a different document: the key was accepted and not used"
    )


def test_an_agent_job_is_created_and_published(
    client: TestClient, app: FastAPI, seeded: Seeded
) -> None:
    """`POST /jobs` for an agent run: a job id, a run id, and a reference on the bus.

    The payload assertion is deliberately about what is ABSENT. `subject` is the user's question;
    it is part of the idempotency hash and must never ride the broker, because RabbitMQ carries
    references only (CLAUDE.md section 5). `guard_payload` enforces that and
    `test_broker_contract.py` pins it — this checks the route actually goes through it.
    """
    question = "CANARY-QUESTION which obligations apply?"
    body = {"kind": "agent", "subject": question, "corpus_id": CORPUS}
    response = client.post(
        "/api/v1/jobs", json=body, headers=_headers(seeded, **{"Idempotency-Key": "it-job-1"})
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["kind"] == "agent" and job["state"] == "queued"
    assert job["run_id"].startswith("run-")

    publisher = app.state.publisher
    assert isinstance(publisher, RecordingPublisher)
    assert len(publisher.published) == 1, publisher.published
    _exchange, _routing_key, payload, _sent = publisher.published[0]
    assert question not in str(payload), "the user's question reached the broker"
    assert "subject" not in payload

    listed = client.get("/api/v1/jobs", headers=_headers(seeded))
    assert listed.status_code == 200, listed.text
    assert [item["job_id"] for item in listed.json()["items"]] == [job["job_id"]]

    replay = client.post(
        "/api/v1/jobs", json=body, headers=_headers(seeded, **{"Idempotency-Key": "it-job-1"})
    )
    assert replay.status_code == 202 and replay.json() == job, replay.text


def test_the_event_journal_round_trips_through_emit_and_since(app: FastAPI, seeded: Seeded) -> None:
    """`emit()` appends and `EventJournal.since` replays the gap — the resume contract.

    Driven against the journal `wire()` registered rather than a bespoke one, so the day
    `agui_event_journal` (migration 0007) is wired this exercises SQL with no edit here. The
    `AguiEvent` revalidation on the way out is the important half: `ws_router`'s SSE path
    reconstructs an `AguiEvent` from the row, and a row the model rejects would break the stream
    mid-flight rather than at the insert.
    """
    from app.realtime.events import AguiEvent, journal_row
    from app.realtime.service import emit

    journal = app.state.event_journal
    context = RequestContext(
        tenant_id=TenantId(seeded.a.tenant_id),
        user_id=seeded.a.user_id,
        roles=frozenset({Role.EDITOR}),
        acl_version="0",
        corpus_id=CORPUS,
        run_id=RunId("run-journal-probe"),
        correlation_id=CorrelationId("cid-0123456789abcdef"),
    )
    event = AguiEvent(
        event="step_progress",
        run_id="run-journal-probe",
        correlation_id=CorrelationId("cid-0123456789abcdef"),
        sequence=0,
        emitted_at=datetime(2026, 12, 3, 12, 0, tzinfo=UTC),
        progress=0.5,
    )

    async def round_trip() -> tuple[int, tuple[dict[str, object], ...]]:
        await emit(context, event, journal=journal, fanout=app.state.fanout)
        second = await emit(context, event, journal=journal, fanout=app.state.fanout)
        rows = tuple(
            await journal.since(
                tenant_id=seeded.a.tenant_id, run_id="run-journal-probe", after=0, limit=10
            )
        )
        return second, rows

    second_sequence, rows = run(round_trip())

    assert second_sequence >= 1, "the journal did not assign a monotonic sequence"
    assert rows, "`since` replayed nothing after two appends"
    # Every replayed row must survive `AguiEvent` validation, minus the tenant id — the one
    # column that must never reach a browser.
    for row in rows:
        assert "tenant_id" in row, "the journal row lost its tenant scope"
        revalidated = AguiEvent.model_validate(
            {key: value for key, value in row.items() if key != "tenant_id"}
        )
        assert revalidated.run_id == "run-journal-probe"
    sequences = [int(str(row["sequence"])) for row in rows]
    assert sequences == sorted(sequences), sequences
    # The stored row carries only what an adapter can persist; `journal_row` is the single place
    # that decides which fields those are.
    assert set(rows[0]) <= set(journal_row(event, tenant_id=seeded.a.tenant_id)) | {"sequence"}


def test_the_committed_fixture_seeds_distinct_tenants(seeded: Seeded) -> None:
    """The fixture's own invariants, named so the report states them.

    Removal is proved per table inside `db_seed._teardown`, which raises rather than returning
    when a row survives. This asserts the other half: that two distinct tenants exist, so every
    isolation claim in this suite had something to be isolated from.
    """
    assert seeded.tenants, "the fixture seeded nothing, so nothing above was integrated with"
    assert len({tenant.tenant_id for tenant in seeded.tenants}) == len(seeded.tenants)

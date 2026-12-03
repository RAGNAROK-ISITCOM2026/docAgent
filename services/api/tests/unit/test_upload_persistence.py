"""Upload persistence and the held OCR job: the document row, its version, and the publish gate."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import Role, Sensitivity
from factories import make_context

from app.composition import InMemoryDocumentRepository, InMemoryJobRepository, LoggingPublisher
from app.documents.quarantine import AntivirusVerdict
from app.documents.schemas import DocumentState, UploadDeclaration
from app.documents.service import accept_upload, read_document, store_upload, upload_object_key
from app.errors import InternalError, NotFound
from app.jobs.routing import JobKind, JobState, may_transition
from app.jobs.service import create_job
from app.policy.acl import ResourceState
from app.policy.quotas import DEFAULT_POLICY

PDF = b"%PDF-1.7\n" + b"x" * 64
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _editor() -> Any:
    return make_context(roles={Role.EDITOR, Role.READER})


def _declaration(corpus_id: str = "corpus-main") -> UploadDeclaration:
    return UploadDeclaration(
        corpus_id=corpus_id,
        declared_media_type="application/pdf",
        declared_byte_count=len(PDF),
        sensitivity=Sensitivity.INTERNAL,
        legal_basis_ref="lb-1",
    )


def _accept(
    verdict: AntivirusVerdict, *, legal_basis: bool = True, corpus_id: str = "corpus-main"
) -> tuple[Any, UploadDeclaration, Any]:
    context = _editor()
    declaration = _declaration(corpus_id)
    accepted = accept_upload(
        context,
        declaration,
        head=PDF[:16],
        data=PDF,
        quota_policy=DEFAULT_POLICY,
        verdict=verdict,
        legal_basis_present=legal_basis,
        document_id="doc-1",
        version_id="v-1",
        now=NOW,
    )
    return context, declaration, accepted


def test_the_document_row_and_its_first_version_are_persisted() -> None:
    """A clean upload reaches the repository as a row plus one immutable version."""
    context, declaration, accepted = _accept(AntivirusVerdict.CLEAN)
    repository = InMemoryDocumentRepository()
    stored = asyncio.run(
        store_upload(context, accepted, declaration=declaration, repository=repository, now=NOW)
    )
    assert stored.metadata.document_id == "doc-1"
    assert stored.metadata.content_hash == accepted.content_hash
    versions = asyncio.run(
        repository.versions(filters={"tenant_id": str(context.tenant_id), "document_id": "doc-1"})
    )
    assert [version.version_id for version in versions] == ["v-1"]
    assert versions[0].content_hash == accepted.content_hash


def test_the_uploader_is_the_only_principal_on_a_new_document() -> None:
    """A brand-new document grants nobody but its uploader, and no role at all."""
    context, declaration, accepted = _accept(AntivirusVerdict.CLEAN)
    repository = InMemoryDocumentRepository()
    stored = asyncio.run(
        store_upload(context, accepted, declaration=declaration, repository=repository, now=NOW)
    )
    assert stored.acl.principals == frozenset({context.user_id})
    assert stored.acl.roles_allowed == frozenset()
    assert not stored.acl.rag_enabled


def test_the_stored_acl_carries_the_gate_state_not_a_readable_default() -> None:
    """A quarantined document is stored quarantined, so the predicate refuses to read it."""
    context, declaration, accepted = _accept(AntivirusVerdict.UNAVAILABLE)
    assert accepted.state is DocumentState.QUARANTINED
    repository = InMemoryDocumentRepository()
    stored = asyncio.run(
        store_upload(context, accepted, declaration=declaration, repository=repository, now=NOW)
    )
    assert stored.acl.state is ResourceState.QUARANTINED
    # Reading it back is refused as `not_found` — for its own uploader.
    with pytest.raises(NotFound):
        asyncio.run(read_document(context, "doc-1", repository=repository))


def test_a_repository_that_loses_the_tenant_scope_fails_the_request() -> None:
    """The re-read is the ACL re-check applied to a write: an invisible row is not a success."""

    class Invisible(InMemoryDocumentRepository):
        async def get(self, *, filters: Mapping[str, Any]) -> None:
            return None

    context, declaration, accepted = _accept(AntivirusVerdict.CLEAN)
    with pytest.raises(InternalError) as caught:
        asyncio.run(
            store_upload(
                context, accepted, declaration=declaration, repository=Invisible(), now=NOW
            )
        )
    assert caught.value.details["reason_code"] == "write_not_scoped"


def test_the_object_key_is_tenant_scoped_in_its_first_segment() -> None:
    """A key that no tenant scope could have produced must not be storable."""
    context = _editor()
    assert (
        upload_object_key(context, document_id="doc-1", version_id="v-1")
        == f"{context.tenant_id}/doc-1/v-1"
    )


def test_a_released_document_publishes_its_ocr_job() -> None:
    """Clean plus a legal basis is the only combination that reaches the broker."""
    _, _, accepted = _accept(AntivirusVerdict.CLEAN)
    assert accepted.publish_ocr_job


@pytest.mark.parametrize(
    ("verdict", "legal_basis"),
    [
        (AntivirusVerdict.UNAVAILABLE, True),
        (AntivirusVerdict.PENDING, True),
        (AntivirusVerdict.CLEAN, False),
    ],
)
def test_a_quarantined_document_records_the_job_but_publishes_nothing(
    verdict: AntivirusVerdict, legal_basis: bool
) -> None:
    """`publish=False` keeps the durable intent in PostgreSQL, off the bus, and says so.

    The row is `held`, not `queued`: a withheld job recorded as queued is indistinguishable from
    one the broker has already seen, and an operator hunting stuck work could not tell them
    apart. `held` is also not terminal — releasing the document moves it to `queued`.
    """
    context, _, accepted = _accept(verdict, legal_basis=legal_basis)
    assert not accepted.publish_ocr_job
    repository = InMemoryJobRepository()
    publisher = LoggingPublisher()
    record = asyncio.run(
        create_job(
            context,
            kind=JobKind.OCR,
            job_id="job-1",
            run_id=None,
            references={
                "document_id": "doc-1",
                "version_id": "v-1",
                "object_ref": "tenant-a/doc-1/v-1",
            },
            policy=DEFAULT_POLICY,
            used=0,
            queue_depth=0,
            backpressure_threshold=10,
            repository=repository,
            publisher=publisher,
            now=NOW,
            publish=accepted.publish_ocr_job,
            hold_reason_code=accepted.gate.reason.value,
        )
    )
    assert record.state is JobState.HELD
    assert publisher.published == ()
    # Releasable, not a dead end.
    assert may_transition(JobState.HELD, JobState.QUEUED)
    assert not may_transition(JobState.HELD, JobState.RUNNING)
    assert asyncio.run(
        repository.get(filters={"tenant_id": str(context.tenant_id), "job_id": "job-1"})
    )


def test_a_released_document_reaches_the_publisher_on_the_ocr_route() -> None:
    """The same call with the gate open does publish, and only onto `ocr.extract`."""
    context, _, accepted = _accept(AntivirusVerdict.CLEAN)
    publisher = LoggingPublisher()
    asyncio.run(
        create_job(
            context,
            kind=JobKind.OCR,
            job_id="job-2",
            run_id=None,
            references={
                "document_id": "doc-1",
                "version_id": "v-1",
                "object_ref": "tenant-a/doc-1/v-1",
            },
            policy=DEFAULT_POLICY,
            used=0,
            queue_depth=0,
            backpressure_threshold=10,
            repository=InMemoryJobRepository(),
            publisher=publisher,
            now=NOW,
            publish=accepted.publish_ocr_job,
        )
    )
    assert [key for _, key in publisher.published] == ["ocr.extract"]

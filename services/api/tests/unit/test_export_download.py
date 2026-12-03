"""Download-time authorization for an export, and the refusals that are not 404s.

The property worth the whole file: an artefact sitting in the store proves it was allowed to be
made and proves nothing about whether it may be fetched now. A document frozen under art. 18 or
erased after the render must refuse the derived artefact too, or an export becomes a way to keep
reading a document after the right to read it ended.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import Role, Sensitivity
from factories import make_context

from app.composition import InMemoryDocumentRepository, InMemoryRightsRepository
from app.documents.schemas import Document, DocumentState
from app.documents.service import DocumentRow, NewDocument, assert_sources_readable
from app.documents.versions import VersionRecord
from app.errors import Conflict, NotFound
from app.jobs.exports import MEDIA_TYPES, _media_type, _primary, _refuse_absent, _sources_of
from app.policy.acl import AclRecord, ResourceState

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
HASH = "sha256:" + "a" * 64
SOURCES: tuple[dict[str, Any], ...] = ({"document_id": "doc-1", "version_id": "v-1"},)


def _reader() -> Any:
    return make_context(roles={Role.READER, Role.EDITOR})


def _seed(*, state: DocumentState = DocumentState.READY) -> tuple[Any, Any]:
    context = _reader()
    repository = InMemoryDocumentRepository()
    row = DocumentRow(
        acl=AclRecord(
            resource_id="doc-1",
            tenant_id=str(context.tenant_id),
            corpus_id=context.corpus_id,
            acl_version=context.acl_version,
            state=ResourceState(state.value),
            sensitivity=Sensitivity.INTERNAL,
            principals=frozenset({context.user_id}),
        ),
        metadata=Document(
            document_id="doc-1",
            corpus_id=context.corpus_id,
            state=state,
            sensitivity=Sensitivity.INTERNAL,
            content_hash=HASH,
            created_at=NOW,
        ),
    )
    asyncio.run(
        repository.insert(
            NewDocument(
                tenant_id=str(context.tenant_id),
                corpus_id=context.corpus_id,
                owner_principal=context.user_id,
                object_key=f"{context.tenant_id}/doc-1/v-1",
                row=row,
                version=VersionRecord(
                    document_id="doc-1", version_id="v-1", content_hash=HASH, created_at=NOW
                ),
            )
        )
    )
    return context, repository


def _check(context: Any, repository: Any, rights: Any = None, sources: Any = SOURCES) -> None:
    asyncio.run(
        assert_sources_readable(
            context, sources, repository=repository, rights_repository=rights, stage="download"
        )
    )


def test_a_readable_source_passes() -> None:
    """The happy path: the document the export was built from is still readable."""
    context, repository = _seed()
    _check(context, repository)


def test_an_erased_source_refuses_the_artefact() -> None:
    """The art. 17 case: the bytes outlived the right to read what they were made from."""
    context, repository = _seed(state=DocumentState.ERASED)
    with pytest.raises(NotFound):
        _check(context, repository)


def test_a_quarantined_source_refuses_the_artefact() -> None:
    """A source no longer in a readable state refuses, whatever the artefact says."""
    context, repository = _seed(state=DocumentState.QUARANTINED)
    with pytest.raises(NotFound):
        _check(context, repository)


def test_another_tenants_caller_cannot_fetch_the_artefact() -> None:
    """Tenant isolation reaches derived artefacts, not only documents."""
    _, repository = _seed()
    with pytest.raises(Exception) as caught:
        _check(make_context(tenant_id="tenant-b", roles={Role.READER, Role.EDITOR}), repository)
    assert caught.value.code in {"not_found", "tenant_isolation_violation"}


def test_a_source_the_caller_no_longer_has_a_grant_for_refuses() -> None:
    """An ACL narrowed after the export must narrow the export too."""
    _, repository = _seed()
    other = make_context(user_id="user-2", roles={Role.READER, Role.EDITOR})
    with pytest.raises(NotFound):
        _check(other, repository)


def test_an_export_naming_no_source_refuses() -> None:
    """ "Nothing to check" must never read as "everything allowed"."""
    context, repository = _seed()
    with pytest.raises(NotFound):
        _check(context, repository, sources=())


def test_a_source_without_a_document_id_refuses() -> None:
    """A source that cannot be resolved cannot be authorised."""
    context, repository = _seed()
    with pytest.raises(NotFound):
        _check(context, repository, sources=({"version_id": "v-1"},))


def test_a_rights_repository_that_cannot_answer_refuses() -> None:
    """ "We could not check whether this is frozen" must not resolve to "it is not frozen"."""

    class Broken(InMemoryRightsRepository):
        async def list(self, *, filters: Mapping[str, Any]) -> Any:
            raise RuntimeError("register unavailable")

    context, repository = _seed()
    with pytest.raises(Exception) as caught:
        _check(context, repository, rights=Broken())
    assert caught.value.details["reason_code"] == "restriction_unavailable"


def test_the_sources_are_read_from_the_manifest() -> None:
    """The check runs against what the artefact recorded, not against the request."""
    assert _sources_of({"sources": SOURCES}) == list(SOURCES)
    with pytest.raises(NotFound):
        _sources_of({"sources": ()})
    with pytest.raises(NotFound):
        _sources_of({})


def test_the_primary_artefact_is_the_one_the_manifest_describes() -> None:
    """A manifest can record several files; `manifest_of` names the one being served."""
    manifest = {
        "manifest_of": "exports/t/r/e/v1/export.pdf",
        "artifacts": (
            {"path": "exports/t/r/e/v1/other.csv", "media_type": "text/csv; charset=utf-8"},
            {"path": "exports/t/r/e/v1/export.pdf", "media_type": "application/pdf"},
        ),
    }
    assert _primary(manifest)["media_type"] == "application/pdf"


@pytest.mark.parametrize(("fmt", "media_type"), sorted(MEDIA_TYPES.items()))
def test_each_format_is_served_under_its_own_media_type(fmt: str, media_type: str) -> None:
    """Measured by teammate E across all four formats."""
    assert _media_type({"format": fmt, "artifacts": ()}) == media_type


def test_an_unrecognised_media_type_is_refused_not_guessed() -> None:
    """A stored artefact whose type nobody classified must not be served at all."""
    with pytest.raises(Conflict) as caught:
        _media_type({"format": "xlsx", "artifacts": ({"media_type": "text/html"},)})
    assert caught.value.details["reason_code"] == "export_format_unknown"


def _scope() -> dict[str, Any]:
    return {"tenant_id": str(_reader().tenant_id), "export_id": "export-1"}


class _Store:
    def __init__(self, state: str | None) -> None:
        self.state = state

    async def status_of(self, *, filters: Mapping[str, Any]) -> str | None:
        return self.state


@pytest.mark.parametrize("state", ["pending", "queued", "running"])
def test_a_render_still_in_flight_is_a_retryable_409_not_a_404(state: str) -> None:
    """The job exists; telling the client it does not would stop it retrying."""
    with pytest.raises(Conflict) as caught:
        asyncio.run(_refuse_absent(_Store(state), _scope(), "export-1", context=_reader()))
    assert caught.value.details["reason_code"] == "export_pending"


def test_an_rtl_pdf_refusal_names_the_alternative() -> None:
    """The Arabic PDF engine failing loudly is deliberate; DOCX is the Arabic path today."""
    with pytest.raises(Conflict) as caught:
        asyncio.run(
            _refuse_absent(_Store("renderer_unavailable"), _scope(), "export-1", context=_reader())
        )
    assert caught.value.details["reason_code"] == "export_renderer_unavailable"
    assert caught.value.details["kind"] == "docx"


def test_a_failed_render_is_a_409_with_its_own_code() -> None:
    """Distinguishable from "still rendering", so a client stops retrying."""
    with pytest.raises(Conflict) as caught:
        asyncio.run(_refuse_absent(_Store("failed"), _scope(), "export-1", context=_reader()))
    assert caught.value.details["reason_code"] == "export_failed"


def test_an_unknown_export_is_a_404() -> None:
    """No job, no artefact, nothing pending: the export does not exist."""
    with pytest.raises(NotFound):
        asyncio.run(_refuse_absent(_Store(None), _scope(), "export-1", context=_reader()))


def test_the_helper_refuses_an_unscoped_call_rather_than_trusting_its_caller() -> None:
    """A helper that performs its own read deserves its own assertion.

    The static gate cannot follow `filters` across a function boundary, and the honest way to
    satisfy it is to make the invariant local — which also makes it true, not just visible.
    """
    with pytest.raises(Exception) as caught:
        asyncio.run(_refuse_absent(_Store(None), {}, "export-1", context=_reader()))
    assert caught.value.code == "tenant_isolation_violation"


def test_the_helper_refuses_another_tenants_filters() -> None:
    """Re-checking the scope is what makes a mismatched filter impossible to pass down."""
    foreign = {"tenant_id": "tenant-b", "export_id": "export-1"}
    with pytest.raises(Exception) as caught:
        asyncio.run(_refuse_absent(_Store(None), foreign, "export-1", context=_reader()))
    assert caught.value.code == "tenant_isolation_violation"

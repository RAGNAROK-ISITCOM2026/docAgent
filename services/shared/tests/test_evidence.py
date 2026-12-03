from __future__ import annotations

from datetime import UTC, datetime

import pytest
from conftest import SECRET_BODY, make_chunk, make_pack, make_provenance, make_scored, make_subject
from pydantic import ValidationError

from docagent_shared import (
    Chunk,
    ChunkId,
    DocumentId,
    EvidencePack,
    EvidenceProfile,
    FieldInvariantError,
    Provenance,
    ScoredChunk,
    SectionAssignment,
    Sensitivity,
    TenantId,
    TenantIsolationError,
    VersionId,
)

# --- Provenance ---------------------------------------------------------------


def test_provenance_happy_path() -> None:
    assert make_provenance().page == 3


@pytest.mark.parametrize("page", [0, -1, -100])
def test_page_must_be_at_least_one(page: int) -> None:
    with pytest.raises(ValidationError):
        make_provenance(page=page)


@pytest.mark.parametrize("blank", ["", "   "])
def test_content_hash_must_not_be_empty(blank: str) -> None:
    with pytest.raises(ValidationError):
        Provenance(
            document_id=DocumentId("doc-1"),
            version_id=VersionId("ver-1"),
            content_hash=blank,
            page=1,
            block_id="p1-b1",
        )


@pytest.mark.parametrize("field", ["document_id", "version_id", "block_id"])
def test_provenance_identifiers_must_not_be_empty(field: str) -> None:
    fields = {
        "document_id": "doc-1",
        "version_id": "ver-1",
        "content_hash": "sha256:1",
        "page": 1,
        "block_id": "p1-b1",
    }
    fields[field] = "  "
    with pytest.raises(ValidationError):
        # Deliberately invalid input: no TypedDict can describe a mapping whose values are the
        # correct types except for the one field under test, which is blank on purpose.
        Provenance(**fields)  # type: ignore[arg-type]


def test_provenance_frozen() -> None:
    provenance = make_provenance()
    with pytest.raises(ValidationError):
        provenance.page = 9


# --- Chunk --------------------------------------------------------------------


def test_tenant_id_must_not_be_empty() -> None:
    with pytest.raises(ValidationError):
        make_chunk(tenant_id="   ")


def test_chunk_text_must_not_be_empty() -> None:
    with pytest.raises(FieldInvariantError):
        make_chunk(text="  ")


def test_negative_token_count_rejected() -> None:
    with pytest.raises(ValidationError):
        Chunk(
            chunk_id=ChunkId("c"),
            tenant_id=TenantId("t"),
            text="x",
            provenance=make_provenance(),
            token_count=-1,
            sensitivity=Sensitivity.PUBLIC,
        )


def test_chunk_repr_hides_document_text() -> None:
    chunk = make_chunk()
    for rendered in (repr(chunk), str(chunk), f"{chunk}"):
        assert SECRET_BODY not in rendered
        assert "Benali" not in rendered
    assert "text_chars=" in repr(chunk)


def test_chunk_log_fields_hold_identifiers_only() -> None:
    fields = make_chunk().log_fields()
    assert "text" not in fields
    assert fields["document_id"] == "doc-1"


# --- ScoredChunk --------------------------------------------------------------


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_scores_rejected(bad: float) -> None:
    with pytest.raises(ValidationError):
        ScoredChunk(chunk=make_chunk(), score=bad)
    with pytest.raises(ValidationError):
        ScoredChunk(chunk=make_chunk(), score=0.1, rerank_score=bad)


def test_effective_score_prefers_the_rerank() -> None:
    assert ScoredChunk(chunk=make_chunk(), score=0.2).effective_score == 0.2
    assert ScoredChunk(chunk=make_chunk(), score=0.2, rerank_score=0.9).effective_score == 0.9


def test_scored_chunk_repr_hides_text() -> None:
    assert "Benali" not in repr(make_scored())


# --- EvidencePack -------------------------------------------------------------


def test_pack_happy_path() -> None:
    pack = make_pack()
    assert pack.tenant_id == "tenant-a"
    assert not pack.is_empty
    assert not pack.truncated


def test_empty_pack_has_no_tenant() -> None:
    pack = EvidencePack(
        subject=make_subject(),
        chunks=(),
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        corpus_id="corpus-legal",
        truncated=False,
    )
    assert pack.tenant_id is None
    assert pack.is_empty


def test_mixed_tenant_pack_raises_tenant_isolation_error() -> None:
    with pytest.raises(TenantIsolationError) as raised:
        make_pack(
            make_scored(score=0.9, chunk_id="chunk-1", tenant_id="tenant-a"),
            make_scored(score=0.8, chunk_id="chunk-2", tenant_id="tenant-b"),
        )
    assert raised.value.code == "tenant_isolation_violation"
    assert raised.value.details["tenant_count"] == 2


def test_mixed_tenant_error_details_contain_no_text() -> None:
    with pytest.raises(TenantIsolationError) as raised:
        make_pack(
            make_scored(chunk_id="chunk-1", tenant_id="tenant-a"),
            make_scored(chunk_id="chunk-2", tenant_id="tenant-b"),
        )
    assert "Benali" not in repr(raised.value.details)


def test_three_tenants_also_raise() -> None:
    with pytest.raises(TenantIsolationError):
        make_pack(
            make_scored(chunk_id="c1", tenant_id="tenant-a"),
            make_scored(chunk_id="c2", tenant_id="tenant-b"),
            make_scored(chunk_id="c3", tenant_id="tenant-c"),
        )


def test_same_tenant_many_chunks_is_accepted() -> None:
    pack = make_pack(
        make_scored(chunk_id="c1", tenant_id="tenant-a"),
        make_scored(chunk_id="c2", tenant_id="tenant-a"),
    )
    assert len(pack.chunks) == 2


def test_empty_corpus_id_rejected() -> None:
    with pytest.raises(ValidationError):
        EvidencePack(
            subject=make_subject(),
            chunks=(),
            retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
            corpus_id=" ",
            truncated=False,
        )


def test_ranked_is_deterministic_and_breaks_ties_by_chunk_id() -> None:
    pack = make_pack(
        make_scored(score=0.5, chunk_id="c-b"),
        make_scored(score=0.9, chunk_id="c-a"),
        make_scored(score=0.5, chunk_id="c-a2"),
    )
    assert [scored.chunk.chunk_id for scored in pack.ranked()] == ["c-a", "c-a2", "c-b"]
    assert pack.ranked() == pack.ranked()


def test_for_section_returns_the_assignment_when_present() -> None:
    base = make_pack(
        make_scored(score=0.9, chunk_id="c1"),
        make_scored(score=0.1, chunk_id="c2"),
    )
    pack = base.model_copy(
        update={"assignments": (SectionAssignment(section_id="sec-1", chunk_ids=(ChunkId("c2"),)),)}
    )
    assert [scored.chunk.chunk_id for scored in pack.for_section("sec-1")] == ["c2"]


def test_for_section_falls_back_to_the_whole_ranked_pack() -> None:
    pack = make_pack(make_scored(score=0.1, chunk_id="c1"), make_scored(score=0.9, chunk_id="c2"))
    assert pack.for_section("unplanned") == pack.ranked()


def test_assignment_referencing_an_unknown_chunk_is_refused() -> None:
    with pytest.raises(FieldInvariantError):
        EvidencePack(
            subject=make_subject(),
            chunks=(make_scored(chunk_id="c1"),),
            retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
            corpus_id="corpus-legal",
            truncated=False,
            assignments=(SectionAssignment(section_id="sec-1", chunk_ids=(ChunkId("ghost"),)),),
        )


def test_duplicate_section_assignment_is_refused() -> None:
    assignment = SectionAssignment(section_id="sec-1", chunk_ids=(ChunkId("c1"),))
    with pytest.raises(FieldInvariantError):
        EvidencePack(
            subject=make_subject(),
            chunks=(make_scored(chunk_id="c1"),),
            retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
            corpus_id="corpus-legal",
            truncated=False,
            assignments=(assignment, assignment),
        )


def test_duplicate_chunk_ids_in_one_assignment_are_refused() -> None:
    with pytest.raises(ValidationError):
        SectionAssignment(section_id="sec-1", chunk_ids=(ChunkId("c1"), ChunkId("c1")))


def test_pack_repr_and_log_fields_hide_text() -> None:
    pack = make_pack()
    assert "Benali" not in repr(pack)
    assert "Benali" not in str(pack.log_fields())


# --- Sensitivity --------------------------------------------------------------


def test_sensitivity_values_match_the_contract() -> None:
    assert {member.value for member in Sensitivity} == {
        "public",
        "internal",
        "confidential",
        "sensitive",
    }


def test_rank_order_is_increasingly_restrictive() -> None:
    assert (
        Sensitivity.PUBLIC.rank
        < Sensitivity.INTERNAL.rank
        < Sensitivity.CONFIDENTIAL.rank
        < Sensitivity.SENSITIVE.rank
    )


@pytest.mark.parametrize(
    "unknown", [None, "", "  ", "unknown", "top-secret", 7, object(), [], True]
)
def test_unknown_sensitivity_fails_closed_to_sensitive(unknown: object) -> None:
    assert Sensitivity.resolve(unknown) is Sensitivity.SENSITIVE
    assert Sensitivity.resolve(unknown) is Sensitivity.most_restrictive()


@pytest.mark.parametrize("value", ["public", "INTERNAL", " confidential ", "sensitive"])
def test_known_sensitivity_resolves_exactly(value: str) -> None:
    assert Sensitivity.resolve(value) is Sensitivity(value.strip().lower())


def test_resolve_is_idempotent_on_members() -> None:
    assert Sensitivity.resolve(Sensitivity.PUBLIC) is Sensitivity.PUBLIC


def test_strictest_takes_the_most_restrictive() -> None:
    assert Sensitivity.strictest(["public", "confidential"]) is Sensitivity.CONFIDENTIAL
    assert Sensitivity.strictest(["public", "nonsense"]) is Sensitivity.SENSITIVE


def test_strictest_of_nothing_is_sensitive_not_public() -> None:
    assert Sensitivity.strictest([]) is Sensitivity.SENSITIVE


def test_invalid_sensitivity_is_rejected_at_construction_rather_than_coerced() -> None:
    with pytest.raises(ValidationError):
        Chunk(
            chunk_id=ChunkId("c"),
            tenant_id=TenantId("t"),
            text="x",
            provenance=make_provenance(),
            token_count=1,
            sensitivity="top-secret",  # type: ignore[arg-type]
        )


# --- EvidenceProfile ----------------------------------------------------------


def _profile(**overrides: object) -> EvidenceProfile:
    fields: dict[str, object] = {
        "chunk_count": 5,
        "distinct_documents": 2,
        "chunks_with_dates": 3,
        "numeric_dense_chunks": 1,
        "max_score": 0.88,
        "languages": frozenset({"fr"}),
    }
    fields.update(overrides)
    return EvidenceProfile(**fields)  # type: ignore[arg-type]


def test_profile_has_no_text_field_by_design() -> None:
    assert "text" not in EvidenceProfile.model_fields
    assert not any(field.annotation is str for field in EvidenceProfile.model_fields.values())


def test_profile_happy_path() -> None:
    assert _profile().chunk_count == 5
    assert not _profile().is_empty
    assert _profile(
        chunk_count=0, distinct_documents=0, chunks_with_dates=0, numeric_dense_chunks=0
    ).is_empty


@pytest.mark.parametrize(
    "field", ["chunk_count", "distinct_documents", "chunks_with_dates", "numeric_dense_chunks"]
)
def test_profile_counts_cannot_be_negative(field: str) -> None:
    with pytest.raises(ValidationError):
        _profile(**{field: -1})


@pytest.mark.parametrize(
    "field", ["distinct_documents", "chunks_with_dates", "numeric_dense_chunks"]
)
def test_profile_subcounts_cannot_exceed_chunk_count(field: str) -> None:
    with pytest.raises(ValidationError):
        _profile(**{field: 6})


def test_non_empty_profile_needs_a_document() -> None:
    with pytest.raises(ValidationError):
        _profile(distinct_documents=0)


def test_profile_max_score_must_be_finite() -> None:
    with pytest.raises(ValidationError):
        _profile(max_score=float("nan"))


def test_profile_languages_normalised_and_non_blank() -> None:
    assert _profile(languages=frozenset({"FR", " ar "})).languages == frozenset({"fr", "ar"})
    with pytest.raises(ValidationError):
        _profile(languages=frozenset({" "}))


def test_profile_frozen_and_hashable() -> None:
    profile = _profile()
    with pytest.raises(ValidationError):
        profile.chunk_count = 1
    assert hash(profile) == hash(_profile())

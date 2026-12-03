"""Content hashes, version chains, provenance completeness and object-key safety."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from factories import make_context

from app.core.cache import MAX_TTL_SECONDS, ScopedCache, scoped_key
from app.documents.versions import (
    VersionRecord,
    build_provenance,
    content_hash,
    hash_stream,
    is_content_hash,
    new_version,
    newest_first,
    object_key,
)
from app.errors import InternalError, ValidationFailed

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def version(version_id: str = "v-1", created_at: datetime = NOW) -> VersionRecord:
    return new_version(
        document_id="doc-1",
        version_id=version_id,
        data_hash=content_hash(b"bytes"),
        created_at=created_at,
    )


def test_hash_is_stable_and_prefixed() -> None:
    assert content_hash(b"bytes") == content_hash(b"bytes")
    assert is_content_hash(content_hash(b"bytes"))


def test_streamed_hash_matches_the_buffered_one() -> None:
    assert hash_stream([b"by", b"tes"]) == content_hash(b"bytes")


def test_a_malformed_hash_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        new_version(document_id="doc-1", version_id="v-1", data_hash="deadbeef", created_at=NOW)


def test_version_chain_cannot_cross_documents() -> None:
    other = new_version(
        document_id="doc-2", version_id="v-9", data_hash=content_hash(b"x"), created_at=NOW
    )
    with pytest.raises(ValidationFailed):
        new_version(
            document_id="doc-1",
            version_id="v-2",
            data_hash=content_hash(b"y"),
            created_at=NOW,
            previous=other,
        )


def test_a_new_version_records_what_it_supersedes_without_mutating_it() -> None:
    first = version("v-1")
    second = new_version(
        document_id="doc-1",
        version_id="v-2",
        data_hash=content_hash(b"new"),
        created_at=NOW + timedelta(days=1),
        previous=first,
    )
    assert second.supersedes == "v-1" and first.supersedes is None


def test_versions_are_listed_newest_first() -> None:
    older = version("v-1", NOW)
    newer = version("v-2", NOW + timedelta(days=1))
    assert [entry.version_id for entry in newest_first([older, newer])] == ["v-2", "v-1"]


def test_provenance_requires_a_resolvable_page_and_block() -> None:
    provenance = build_provenance(
        document_id="doc-1", version=version(), page_number=7, block_id="p7-b12"
    )
    assert provenance.source_hash == version().content_hash
    with pytest.raises(ValidationFailed):
        build_provenance(document_id="doc-1", version=version(), page_number=0, block_id="b")


def test_provenance_cannot_cite_another_documents_version() -> None:
    with pytest.raises(ValidationFailed):
        build_provenance(document_id="doc-9", version=version(), page_number=1, block_id="b")


def test_object_key_starts_with_the_tenant() -> None:
    assert object_key("tenant-a", "doc-1", "v-1", "original") == "tenant-a/doc-1/v-1/original"


@pytest.mark.parametrize("segment", ["../etc", "a/b", "", "/absolute", "x" * 70])
def test_object_key_refuses_traversal_and_oversized_segments(segment: str) -> None:
    with pytest.raises(ValidationFailed):
        object_key("tenant-a", segment)


def test_cache_key_carries_tenant_user_acl_version_and_corpus() -> None:
    key = scoped_key(make_context(), "acl", "doc-1")
    assert key == "acl:tenant-a:user-1:7:corpus-main:doc-1"


def test_cache_refuses_a_key_without_a_suffix() -> None:
    with pytest.raises(InternalError):
        scoped_key(make_context(), "acl", "")


def test_cache_refuses_a_ttl_above_the_retention_cap() -> None:
    import asyncio

    class Backend:
        async def get(self, key: str) -> bytes | None:
            return None

        async def setex(self, key: str, ttl_seconds: int, value: bytes) -> None:
            raise AssertionError("must not be reached")

        async def delete_prefix(self, prefix: str) -> int:
            return 0

    cache = ScopedCache(Backend(), default_ttl_seconds=300)
    with pytest.raises(InternalError):
        asyncio.run(
            cache.set(make_context(), "acl", "doc-1", b"1", ttl_seconds=MAX_TTL_SECONDS + 1)
        )

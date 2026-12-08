"""`rag.indexer`: what gets indexed, in which order, with which labels, and what never does."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.evidence import Sensitivity
from docagent_shared.ids import CorrelationId, DocumentId, RunId, TenantId, VersionId

from conftest import FakeEmbeddingPort
from rag.chunking import CHUNKING_STRATEGY_ID, DocumentBlock
from rag.indexer import (
    DocumentIndexScope,
    IndexDeps,
    VectorPoint,
    acl_tokens_for,
    index_document,
    point_id_for,
)

from .conftest import RecordingLogger

TEXT_SENTINEL = "Clause de confidentialité: le salaire de Mme Exemple est 4200 EUR."


class RecordingIndex:
    """`VectorIndexPort` fake that records every call in order."""

    def __init__(self, *, current: int = 0) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.current = current
        self.points: list[VectorPoint] = []

    def ensure_collection(self, dimension: int) -> None:
        self.calls.append(("ensure_collection", {"dimension": dimension}))

    def count_current(self, *, tenant_id: str, document_id: str, match: Mapping[str, str]) -> int:
        self.calls.append(("count_current", {"tenant_id": tenant_id, "match": dict(match)}))
        return self.current

    def upsert(self, points: Sequence[VectorPoint]) -> None:
        self.calls.append(("upsert", {"count": len(points)}))
        self.points.extend(points)

    def delete_document(
        self, *, tenant_id: str, document_id: str, keep_chunk_ids: Collection[str]
    ) -> None:
        self.calls.append(
            ("delete_document", {"tenant_id": tenant_id, "keep": frozenset(keep_chunk_ids)})
        )

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def _ctx(tenant: str = "tenant-a") -> RequestContext:
    return RequestContext(
        tenant_id=TenantId(tenant),
        user_id="user-1",
        roles=frozenset({Role.EDITOR}),
        acl_version="acl-7",
        corpus_id="corpus-1",
        run_id=RunId("run-1"),
        correlation_id=CorrelationId("corr-1"),
    )


def _blocks(tenant: str = "tenant-a", count: int = 3) -> list[DocumentBlock]:
    return [
        DocumentBlock(
            tenant_id=TenantId(tenant),
            document_id=DocumentId("doc-1"),
            version_id=VersionId("v1"),
            content_hash="a" * 64,
            page=1,
            block_id=f"b{index}",
            text=f"{TEXT_SENTINEL} Paragraphe {index}.",
            sensitivity=Sensitivity.CONFIDENTIAL,
        )
        for index in range(count)
    ]


def _scope(**overrides: object) -> DocumentIndexScope:
    values: dict[str, object] = {
        "tenant_id": "tenant-a",
        "document_id": "doc-1",
        "version_id": "v1",
        "corpus_id": "corpus-1",
        "acl_version": "acl-7",
        "acl_tokens": ("role:editor", "user:user-1"),
        "rag_enabled": True,
        "frozen": False,
    }
    values.update(overrides)
    return DocumentIndexScope.model_validate(values)


def _deps(index: RecordingIndex, embedder: FakeEmbeddingPort | None = None) -> IndexDeps:
    return IndexDeps(
        embedder=embedder or FakeEmbeddingPort(), index=index, logger=RecordingLogger()
    )


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"rag_enabled": False}, "rag_not_enabled"),
        ({"frozen": True}, "document_frozen"),
        ({"acl_tokens": ()}, "no_acl_grant"),
    ],
)
def test_a_document_that_may_not_be_indexed_is_removed_and_never_embedded(
    overrides: dict[str, object], reason: str
) -> None:
    index, embedder = RecordingIndex(), FakeEmbeddingPort()
    deps = _deps(index, embedder)
    count = index_document(_blocks(), _scope(**overrides), ctx=_ctx(), deps=deps)
    assert count == 0
    assert embedder.calls == []
    assert index.calls == [("delete_document", {"tenant_id": "tenant-a", "keep": frozenset()})]
    logger = deps.logger
    assert isinstance(logger, RecordingLogger)
    assert ("info", "rag.index.skipped") in [(lvl, ev) for lvl, ev, _ in logger.records]
    assert any(fields.get("reason_code") == reason for _, _, fields in logger.records)


def test_new_points_are_written_before_old_ones_are_deleted() -> None:
    index = RecordingIndex()
    count = index_document(_blocks(), _scope(), ctx=_ctx(), deps=_deps(index))
    assert count == 3
    assert index.names() == ["ensure_collection", "count_current", "upsert", "delete_document"]
    keep = index.calls[-1][1]["keep"]
    assert keep == {str(point.payload["chunk_id"]) for point in index.points}


def test_passages_carry_the_document_grants_and_authorization_facts() -> None:
    index = RecordingIndex()
    index_document(_blocks(), _scope(), ctx=_ctx(), deps=_deps(index))
    payload = index.points[0].payload
    assert payload["tenant_id"] == "tenant-a"
    assert payload["document_id"] == "doc-1"
    assert payload["corpus_id"] == "corpus-1"
    assert payload["acl_any_of"] == ["role:editor", "user:user-1"]
    assert payload["acl_version"] == "acl-7"
    assert payload["sensitivity"] == "confidential"
    assert (payload["rag_enabled"], payload["frozen"], payload["expired"]) == (True, False, False)
    assert payload["embedding_model"] == "fake-embedding"
    assert payload["chunk_strategy"] == CHUNKING_STRATEGY_ID
    assert index.calls[0] == ("ensure_collection", {"dimension": 8})


def test_an_already_current_document_is_not_re_embedded_but_is_still_swept() -> None:
    index, embedder = RecordingIndex(current=3), FakeEmbeddingPort()
    count = index_document(_blocks(), _scope(), ctx=_ctx(), deps=_deps(index, embedder))
    assert count == 3
    assert embedder.calls == []
    assert index.names() == ["ensure_collection", "count_current", "delete_document"]
    match = index.calls[1][1]["match"]
    assert match == {
        "version_id": "v1",
        "acl_version": "acl-7",
        "embedding_version": "1",
        "chunk_strategy": CHUNKING_STRATEGY_ID,
    }


def test_a_stale_count_re_embeds() -> None:
    index, embedder = RecordingIndex(current=2), FakeEmbeddingPort()
    index_document(_blocks(), _scope(), ctx=_ctx(), deps=_deps(index, embedder))
    assert len(embedder.embedded_texts()) == 3


def test_a_document_with_no_text_left_loses_its_points() -> None:
    index = RecordingIndex()
    count = index_document([], _scope(), ctx=_ctx(), deps=_deps(index))
    assert count == 0
    assert index.calls[-1] == ("delete_document", {"tenant_id": "tenant-a", "keep": frozenset()})
    assert "upsert" not in index.names()


def test_blocks_of_another_tenant_are_refused() -> None:
    from docagent_shared.errors import TenantIsolationError

    with pytest.raises(TenantIsolationError):
        index_document(
            _blocks(tenant="tenant-b"), _scope(), ctx=_ctx(), deps=_deps(RecordingIndex())
        )


def test_no_document_text_reaches_a_log_line() -> None:
    index = RecordingIndex()
    deps = _deps(index)
    index_document(_blocks(), _scope(), ctx=_ctx(), deps=deps)
    logger = deps.logger
    assert isinstance(logger, RecordingLogger)
    assert logger.records
    assert TEXT_SENTINEL not in repr(logger.records)
    assert "4200" not in repr(logger.records)


def test_point_ids_are_stable_and_tenant_bound() -> None:
    assert point_id_for("tenant-a", "chunk-1") == point_id_for("tenant-a", "chunk-1")
    assert point_id_for("tenant-a", "chunk-1") != point_id_for("tenant-b", "chunk-1")


def test_acl_tokens_use_the_callers_token_shape_and_drop_blanks() -> None:
    assert acl_tokens_for(["u-2", " ", "u-1"], ["reviewer", ""]) == (
        "role:reviewer",
        "user:u-1",
        "user:u-2",
    )
    # A tenant or corpus token would let every member match: the indexer never emits one.
    tokens = acl_tokens_for(["u-1"], ["editor"])
    assert not any(token.startswith(("tenant:", "corpus:")) for token in tokens)

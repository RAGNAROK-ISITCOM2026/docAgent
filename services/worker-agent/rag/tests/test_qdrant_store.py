"""`rag.qdrant_store` against qdrant-client's in-process local mode: real filters, no server.

Local mode runs the same filter semantics as a server for the conditions used here (match,
match-any, must_not). Payload indexes are accepted and have no effect there, which these tests
do not depend on.
"""

from __future__ import annotations

import pytest

pytest.importorskip("qdrant_client")

from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import DocAgentError
from docagent_shared.evidence import ScoredChunk, Sensitivity
from docagent_shared.ids import (
    CorrelationId,
    DocumentId,
    RunId,
    TenantId,
    VersionId,
)
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent
from qdrant_client import QdrantClient

from conftest import FakeEmbeddingPort
from rag.chunking import DocumentBlock
from rag.filters import CorpusPolicy, build_filters
from rag.indexer import DocumentIndexScope, IndexDeps, index_document
from rag.qdrant_store import (
    QdrantConfigurationError,
    QdrantVectorStore,
    build_qdrant_store,
)

from .conftest import RecordingLogger

DIM = 8

# Expected in local mode (see the module docstring); a server applies the indexes.
pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect:UserWarning")


def _ctx(tenant: str = "tenant-a", role: Role = Role.EDITOR) -> RequestContext:
    return RequestContext(
        tenant_id=TenantId(tenant),
        user_id="user-1",
        roles=frozenset({role}),
        acl_version="acl-7",
        corpus_id="corpus-1",
        run_id=RunId("run-1"),
        correlation_id=CorrelationId("corr-1"),
    )


def _blocks(tenant: str, document: str, version: str = "v1", count: int = 3) -> list[DocumentBlock]:
    return [
        DocumentBlock(
            tenant_id=TenantId(tenant),
            document_id=DocumentId(document),
            version_id=VersionId(version),
            content_hash="a" * 64,
            page=1,
            block_id=f"b{index}",
            text=f"Facture {document} {version} paragraphe {index}.",
            sensitivity=Sensitivity.INTERNAL,
        )
        for index in range(count)
    ]


def _scope(tenant: str, document: str, version: str = "v1", **extra: object) -> DocumentIndexScope:
    values: dict[str, object] = {
        "tenant_id": tenant,
        "document_id": document,
        "version_id": version,
        "corpus_id": "corpus-1",
        "acl_version": "acl-7",
        "acl_tokens": ("role:editor",),
        "rag_enabled": True,
        "frozen": False,
    }
    values.update(extra)
    return DocumentIndexScope.model_validate(values)


@pytest.fixture
def store() -> QdrantVectorStore:
    return QdrantVectorStore(client=QdrantClient(location=":memory:"), collection_name="test")


def _index(store: QdrantVectorStore, tenant: str, document: str, version: str = "v1") -> int:
    deps = IndexDeps(embedder=FakeEmbeddingPort(dim=DIM), index=store, logger=RecordingLogger())
    return index_document(
        _blocks(tenant, document, version),
        _scope(tenant, document, version),
        ctx=_ctx(tenant),
        deps=deps,
    )


def _filters(ctx: RequestContext, documents: tuple[str, ...]) -> dict[str, object]:
    policy = CorpusPolicy(
        corpus_id="corpus-1", legal_basis="contract", purpose="analysis", rag_enabled=True
    )
    subject = Subject(
        text="facture",
        language="fr",
        intent=SubjectIntent.EXTRACT,
        domain=SubjectDomain.LEGAL,
        entities=("facture",),
        confidence=0.9,
    )
    filters = build_filters(ctx, subject, corpus_policy=policy)
    return {**filters, "document_id_in": documents}


def _search(
    store: QdrantVectorStore, ctx: RequestContext, documents: tuple[str, ...]
) -> list[ScoredChunk]:
    vector = FakeEmbeddingPort(dim=DIM).vector("passage: facture")
    return store.search(vector, ctx=ctx, top_k=50, filters=_filters(ctx, documents))


def test_search_before_anything_was_indexed_is_empty(store: QdrantVectorStore) -> None:
    assert _search(store, _ctx(), ("doc-1",)) == []


def test_indexed_passages_come_back_for_the_runs_document_only(store: QdrantVectorStore) -> None:
    _index(store, "tenant-a", "doc-1")
    _index(store, "tenant-a", "doc-2")
    hits = _search(store, _ctx(), ("doc-1",))
    # Fake vectors are random, so some cosines are negative and `score_threshold=0.0` drops them;
    # counts are asserted through `count_current`, scoping through the hits.
    assert hits
    assert {hit.chunk.provenance.document_id for hit in hits} == {"doc-1"}
    assert store.count_current(tenant_id="tenant-a", document_id="doc-2", match={}) == 3


def test_another_tenant_never_sees_a_point_even_with_the_same_document_id(
    store: QdrantVectorStore,
) -> None:
    _index(store, "tenant-a", "doc-1")
    _index(store, "tenant-b", "doc-1")
    hits = _search(store, _ctx("tenant-b"), ("doc-1",))
    assert hits
    assert {str(hit.chunk.tenant_id) for hit in hits} == {"tenant-b"}


def test_a_caller_without_a_matching_grant_retrieves_nothing(store: QdrantVectorStore) -> None:
    _index(store, "tenant-a", "doc-1")  # granted to role:editor only
    assert _search(store, _ctx(role=Role.READER), ("doc-1",)) == []


def test_a_new_version_replaces_the_old_points(store: QdrantVectorStore) -> None:
    _index(store, "tenant-a", "doc-1", "v1")
    _index(store, "tenant-a", "doc-1", "v2")
    hits = _search(store, _ctx(), ("doc-1",))
    assert {str(hit.chunk.provenance.version_id) for hit in hits} == {"v2"}
    assert store.count_current(tenant_id="tenant-a", document_id="doc-1", match={}) == 3


def test_reindexing_the_same_version_is_a_no_op(store: QdrantVectorStore) -> None:
    _index(store, "tenant-a", "doc-1")
    embedder = FakeEmbeddingPort(dim=DIM)
    deps = IndexDeps(embedder=embedder, index=store, logger=RecordingLogger())
    index_document(_blocks("tenant-a", "doc-1"), _scope("tenant-a", "doc-1"), ctx=_ctx(), deps=deps)
    assert embedder.calls == []


def test_withdrawn_rag_opt_in_removes_the_documents_points(store: QdrantVectorStore) -> None:
    _index(store, "tenant-a", "doc-1")
    deps = IndexDeps(embedder=FakeEmbeddingPort(dim=DIM), index=store, logger=RecordingLogger())
    index_document(
        _blocks("tenant-a", "doc-1"),
        _scope("tenant-a", "doc-1", rag_enabled=False),
        ctx=_ctx(),
        deps=deps,
    )
    assert store.count_current(tenant_id="tenant-a", document_id="doc-1", match={}) == 0


def test_deleting_one_tenants_document_leaves_the_other_tenant_alone(
    store: QdrantVectorStore,
) -> None:
    _index(store, "tenant-a", "doc-1")
    _index(store, "tenant-b", "doc-1")
    store.delete_document(tenant_id="tenant-a", document_id="doc-1", keep_chunk_ids=())
    assert store.count_current(tenant_id="tenant-a", document_id="doc-1", match={}) == 0
    assert store.count_current(tenant_id="tenant-b", document_id="doc-1", match={}) == 3


def test_an_unknown_filter_key_is_refused(store: QdrantVectorStore) -> None:
    ctx = _ctx()
    with pytest.raises(QdrantConfigurationError):
        store.search([0.0] * DIM, ctx=ctx, top_k=5, filters={"tenant_id": "tenant-a", "x": 1})


def test_an_empty_document_scope_is_refused_not_widened(store: QdrantVectorStore) -> None:
    with pytest.raises(QdrantConfigurationError):
        _search(store, _ctx(), ())


def test_no_url_means_no_store() -> None:
    assert build_qdrant_store({}) is None
    assert build_qdrant_store({"QDRANT_URL": "  "}) is None


def test_a_url_without_a_key_refuses_without_echoing_the_url() -> None:
    with pytest.raises(DocAgentError) as caught:
        build_qdrant_store({"QDRANT_URL": "http://qdrant:6333"})
    assert caught.value.code == "qdrant_configuration_invalid"
    assert "qdrant:6333" not in str(caught.value)


def test_an_unreadable_key_file_refuses_without_echoing_the_path() -> None:
    env = {"QDRANT_URL": "http://qdrant:6333", "QDRANT_API_KEY_PATH": "/nonexistent/key-file"}
    with pytest.raises(DocAgentError) as caught:
        build_qdrant_store(env)
    assert "/nonexistent/key-file" not in str(caught.value)


def test_a_non_numeric_timeout_is_refused() -> None:
    env = {"QDRANT_URL": "http://qdrant:6333", "QDRANT_API_KEY": "k", "QDRANT_TIMEOUT_SECONDS": "x"}
    with pytest.raises(QdrantConfigurationError):
        build_qdrant_store(env)

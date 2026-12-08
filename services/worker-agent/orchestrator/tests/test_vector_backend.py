"""The vector backend as the worker wires it: per-run indexing, document scope, startup refusals.

The in-memory Qdrant (qdrant-client local mode) stands in for the server, a hash embedder for
e5-small: what is under test is the wiring and the rules, not the model.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import FieldInvariantError, TenantIsolationError
from docagent_shared.evidence import Sensitivity
from docagent_shared.ids import CorrelationId, RunId, TenantId

from conftest import FakeEmbeddingPort
from orchestrator import entrypoint
from orchestrator.adapters.embedder import (
    PASSAGE_PREFIX,
    QUERY_PREFIX,
    E5Embedder,
    LocalE5Model,
)
from orchestrator.adapters.internal_api import EvidenceBlock, EvidenceBlocks
from orchestrator.adapters.run_vector_store import RunDocumentVectorStore, index_scope
from orchestrator.runtime import RuntimeDependencies, build_ports

from .conftest import FixedClock, RecordingLogger

TEXT_SENTINEL = "Le salaire de Mme Exemple est de 4200 EUR par mois."
DIM = 8

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect:UserWarning")


def _ctx(*, tenant: str = "tenant-a", run: str = "run-1") -> RequestContext:
    return RequestContext(
        tenant_id=TenantId(tenant),
        user_id="user-1",
        roles=frozenset({Role.EDITOR}),
        acl_version="acl-7",
        corpus_id="corpus-1",
        run_id=RunId(run),
        correlation_id=CorrelationId("corr-1"),
    )


def _blocks(document: str = "doc-1", **extra: Any) -> EvidenceBlocks:
    values: dict[str, Any] = {
        "acl_version": "acl-7",
        "corpus_id": "corpus-1",
        "rag_enabled": True,
        "frozen": False,
        "blocks": tuple(
            EvidenceBlock(
                document_id=document,
                version_id="v1",
                source_hash="a" * 64,
                page_number=1,
                block_id=f"b{index}",
                text=f"{TEXT_SENTINEL} Paragraphe {index}.",
                sensitivity=Sensitivity.INTERNAL,
            )
            for index in range(3)
        ),
        "acl_principals": ("user-1",),
        "acl_roles": ("editor",),
    }
    values.update(extra)
    return EvidenceBlocks.model_validate(values)


class Fetcher:
    def __init__(self, blocks: EvidenceBlocks) -> None:
        self.blocks = blocks
        self.calls: list[dict[str, object]] = []

    def __call__(self, *, run_id: RunId, tenant_id: TenantId) -> EvidenceBlocks:
        self.calls.append({"run_id": run_id, "tenant_id": tenant_id})
        return self.blocks


def _filters(ctx: RequestContext) -> dict[str, object]:
    return {
        "tenant_id": str(ctx.tenant_id),
        "corpus_id": "corpus-1",
        "acl_version": "acl-7",
        "acl_any_of": ("role:editor", "user:user-1"),
        "sensitivity_in": ("public", "internal", "confidential"),
        "rag_enabled": True,
        "frozen": False,
        "expired": False,
    }


@pytest.fixture
def store() -> Any:
    qdrant = pytest.importorskip("qdrant_client")
    from rag.qdrant_store import QdrantVectorStore

    return QdrantVectorStore(client=qdrant.QdrantClient(location=":memory:"), collection_name="t")


def _run_store(store: Any, fetch: Fetcher, *, logger: RecordingLogger | None = None) -> Any:
    return RunDocumentVectorStore(
        fetch=fetch,
        store=store,
        passage_embedder=FakeEmbeddingPort(dim=DIM),
        run=(RunId("run-1"), TenantId("tenant-a")),
        logger=logger or RecordingLogger(),
    )


def _search(run_store: Any, ctx: RequestContext | None = None) -> list[Any]:
    ctx = ctx or _ctx()
    vector = [1.0] * DIM
    result: list[Any] = run_store.search(vector, ctx=ctx, top_k=20, filters=_filters(ctx))
    return result


def test_the_first_search_indexes_the_runs_document_once(store: Any) -> None:
    fetch = Fetcher(_blocks())
    run_store = _run_store(store, fetch)
    _search(run_store)
    _search(run_store)
    assert len(fetch.calls) == 1
    assert store.count_current(tenant_id="tenant-a", document_id="doc-1", match={}) == 3


def test_search_is_scoped_to_the_runs_document(store: Any) -> None:
    _search(_run_store(store, Fetcher(_blocks("doc-other"))))  # another run indexed doc-other
    hits = _search(_run_store(store, Fetcher(_blocks("doc-1"))))
    assert {str(hit.chunk.provenance.document_id) for hit in hits} <= {"doc-1"}
    assert store.count_current(tenant_id="tenant-a", document_id="doc-other", match={}) == 3


def test_hits_outside_the_run_are_dropped_even_if_the_store_returns_them() -> None:
    class LeakyStore:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        def search(self, vector: Sequence[float], **kwargs: Any) -> list[Any]:
            filters = dict(kwargs.pop("filters"))
            filters["document_id_in"] = ("doc-1", "doc-other")  # ignores the scope on purpose
            result: list[Any] = self.inner.search(vector, filters=filters, **kwargs)
            return result

    qdrant = pytest.importorskip("qdrant_client")
    from rag.qdrant_store import QdrantVectorStore

    inner = QdrantVectorStore(client=qdrant.QdrantClient(location=":memory:"), collection_name="t")
    _search(_run_store(inner, Fetcher(_blocks("doc-other"))))
    hits = _search(_run_store(LeakyStore(inner), Fetcher(_blocks("doc-1"))))
    assert all(str(hit.chunk.provenance.document_id) == "doc-1" for hit in hits)


def test_a_context_of_another_run_or_tenant_is_refused(store: Any) -> None:
    run_store = _run_store(store, Fetcher(_blocks()))
    with pytest.raises(TenantIsolationError):
        _search(run_store, _ctx(run="run-2"))
    with pytest.raises(TenantIsolationError):
        _search(run_store, _ctx(tenant="tenant-b"))


def test_an_acl_drift_between_command_and_read_fails_closed(store: Any) -> None:
    run_store = _run_store(store, Fetcher(_blocks(acl_version="acl-8")))
    with pytest.raises(FieldInvariantError):
        _search(run_store)


def test_a_run_whose_document_returned_no_block_indexes_and_finds_nothing(store: Any) -> None:
    assert _search(_run_store(store, Fetcher(_blocks(blocks=())))) == []


def test_an_older_api_without_grants_indexes_nothing(store: Any) -> None:
    blocks = _blocks()
    legacy = blocks.model_copy(update={"acl_principals": (), "acl_roles": ()})
    assert _search(_run_store(store, Fetcher(legacy))) == []
    assert store.count_current(tenant_id="tenant-a", document_id="doc-1", match={}) == 0


def test_evidence_blocks_from_an_api_without_the_grant_fields_still_parse() -> None:
    raw = _blocks().model_dump()
    del raw["acl_principals"], raw["acl_roles"]
    parsed = EvidenceBlocks.model_validate(raw)
    assert (parsed.acl_principals, parsed.acl_roles) == ((), ())


def test_index_scope_refuses_blocks_spanning_two_versions() -> None:
    blocks = _blocks()
    second = blocks.blocks[0].model_copy(update={"version_id": "v2"})
    mixed = blocks.model_copy(update={"blocks": (*blocks.blocks, second)})
    with pytest.raises(FieldInvariantError):
        index_scope(mixed, TenantId("tenant-a"))


def test_indexing_logs_carry_no_document_text(store: Any) -> None:
    logger = RecordingLogger()
    _search(_run_store(store, Fetcher(_blocks()), logger=logger))
    assert logger.calls
    assert "4200" not in logger.rendered()
    assert TEXT_SENTINEL not in logger.rendered()


# --- the embedder ports ------------------------------------------------------------------------


class FakeModel:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def vectors(self, texts: Sequence[str]) -> list[list[float]]:
        self.texts.extend(texts)
        return [[0.5] * 384 for _ in texts]


def test_each_port_applies_its_own_e5_prefix() -> None:
    model = FakeModel()
    E5Embedder(model, prefix=QUERY_PREFIX).embed(["délai"], ctx=_ctx())  # type: ignore[arg-type]
    E5Embedder(model, prefix=PASSAGE_PREFIX).embed(["texte"], ctx=_ctx())  # type: ignore[arg-type]
    assert model.texts == ["query: délai", "passage: texte"]


def test_an_unknown_prefix_is_refused() -> None:
    with pytest.raises(ValueError):
        E5Embedder(FakeModel(), prefix="search: ")  # type: ignore[arg-type]


def test_the_descriptor_names_model_dimension_and_version() -> None:
    descriptor = E5Embedder(FakeModel(), prefix=QUERY_PREFIX).describe()  # type: ignore[arg-type]
    assert (descriptor.model_id, descriptor.dimension) == ("intfloat/multilingual-e5-small", 384)
    assert descriptor.provider == "local-fastembed"


def test_a_missing_model_cache_refuses_instead_of_downloading(tmp_path: Any) -> None:
    pytest.importorskip("fastembed")
    from orchestrator.adapters import AdapterUnavailable

    with pytest.raises(AdapterUnavailable) as caught:
        LocalE5Model(str(tmp_path / "empty-cache"))
    assert caught.value.code == "embedding_model_unavailable"


# --- startup and wiring ------------------------------------------------------------------------


def test_qdrant_without_fastembed_refuses_at_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("qdrant_client")
    monkeypatch.setitem(sys.modules, "fastembed", None)
    refusal = entrypoint.check_retrieval_settings({"QDRANT_URL": "http://qdrant:6333"})
    assert isinstance(refusal, entrypoint.Refusal)
    assert refusal.code == "embeddings_client_not_installed"


def test_qdrant_with_both_clients_selects_the_vector_backend() -> None:
    pytest.importorskip("qdrant_client")
    pytest.importorskip("fastembed")
    settings = entrypoint.check_retrieval_settings({"QDRANT_URL": "http://qdrant:6333"})
    assert isinstance(settings, entrypoint.RetrievalSettings)
    assert settings.vector_enabled is True


def test_the_vector_backend_replaces_bm25_and_never_runs_beside_it(
    monkeypatch: pytest.MonkeyPatch, store: Any
) -> None:
    query, passage = FakeEmbeddingPort(dim=DIM), FakeEmbeddingPort(dim=DIM)
    monkeypatch.setattr(entrypoint, "build_e5_embedders", lambda env: (query, passage))
    import rag.qdrant_store

    monkeypatch.setattr(rag.qdrant_store, "build_qdrant_store", lambda env: store)
    settings = entrypoint.RetrievalSettings(
        lexical_min_score=0.15, llm_enabled=False, vector_enabled=True
    )
    deps = entrypoint.build_dependencies(
        RecordingLogger(),  # type: ignore[arg-type]
        {"QDRANT_URL": "http://qdrant:6333"},
        api=object(),  # type: ignore[arg-type]
        settings=settings,
    )
    assert deps.passages_factory is None
    assert deps.embedder is query
    assert deps.store_factory is not None
    assert isinstance(deps.store_factory(_ctx()), RunDocumentVectorStore)
    assert deps.min_score != settings.lexical_min_score


def test_build_ports_gives_each_run_its_own_store() -> None:
    made: list[Mapping[str, object]] = []

    def factory(ctx: RequestContext) -> Any:
        made.append({"run_id": ctx.run_id})
        return object()

    from datetime import UTC, datetime

    from orchestrator.tests.test_wiring import _run_input

    deps = RuntimeDependencies(
        logger=RecordingLogger(),
        clock=FixedClock(datetime(2026, 12, 8, tzinfo=UTC)),
        embedder=FakeEmbeddingPort(dim=DIM),
        store_factory=factory,
    )
    build_ports(deps, _ctx(run="run-1"), _run_input())
    build_ports(deps, _ctx(run="run-2"), _run_input())
    assert made == [{"run_id": "run-1"}, {"run_id": "run-2"}]

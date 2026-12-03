"""Unit tests for rag.embeddings: batching, caps, validation, and silent logs."""

from __future__ import annotations

from collections.abc import Sequence

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import TenantIsolationError
from docagent_shared.evidence import Chunk, Provenance, Sensitivity
from docagent_shared.ids import ChunkId, CorrelationId, DocumentId, RunId, TenantId, VersionId
from docagent_shared.ports import EmbeddingDescriptor

from rag import embeddings
from rag.embeddings import EmbeddingBudgetError, EmbeddingError, embed_chunks

SECRET = "CONFIDENTIEL-CLAUSE-{index}-سري"


def make_ctx(tenant: str = "t-1") -> RequestContext:
    return RequestContext(
        tenant_id=TenantId(tenant),
        user_id="u-1",
        roles=frozenset({Role("editor")}),
        acl_version="acl-7",
        corpus_id="corpus-a",
        run_id=RunId("run-1"),
        correlation_id=CorrelationId("corr-1"),
    )


def make_chunk(
    index: int, *, tenant: str = "t-1", tokens: int = 4, chunk_id: str | None = None
) -> Chunk:
    return Chunk(
        chunk_id=ChunkId(chunk_id or f"c-{index}"),
        tenant_id=TenantId(tenant),
        text=SECRET.format(index=index),
        provenance=Provenance(
            document_id=DocumentId("doc-1"),
            version_id=VersionId("v-1"),
            content_hash="h-abc",
            page=1 + index,
            block_id=f"b-{index}",
        ),
        token_count=tokens,
        sensitivity=Sensitivity("confidential"),
    )


class FakeEmbeddingPort:
    """Records batch sizes and the texts it was handed; returns deterministic vectors."""

    def __init__(self, dimension: int = 4) -> None:
        self.dimension = dimension
        self.batch_sizes: list[int] = []
        self.seen_texts: list[str] = []
        self.contexts: list[RequestContext] = []

    def describe(self) -> EmbeddingDescriptor:
        return EmbeddingDescriptor(
            model_id="fake-embedding", dimension=self.dimension, provider="test", version="1"
        )

    def embed(self, texts: Sequence[str], *, ctx: RequestContext) -> list[list[float]]:
        self.batch_sizes.append(len(texts))
        self.seen_texts.extend(texts)
        self.contexts.append(ctx)
        return [
            [float(len(text) + position)] * self.dimension for position, text in enumerate(texts)
        ]


class BrokenPort:
    """Hands back a payload the protocol forbids, so embed_chunks' own validation rejects it."""

    def __init__(self, payload: object) -> None:
        self.payload = payload

    def describe(self) -> EmbeddingDescriptor:
        return EmbeddingDescriptor(model_id="broken", dimension=2, provider="test", version="1")

    def embed(self, texts: Sequence[str], *, ctx: RequestContext) -> list[list[float]]:
        # A provider that breaks its contract cannot be expressed in the conforming type; the
        # deliberate violation is contained here so the call sites stay honestly typed.
        return self.payload  # type: ignore[return-value]


class ShrinkingPort:
    """Second batch comes back with a different dimension."""

    def __init__(self) -> None:
        self.calls = 0

    def describe(self) -> EmbeddingDescriptor:
        return EmbeddingDescriptor(model_id="shrinking", dimension=4, provider="test", version="1")

    def embed(self, texts: Sequence[str], *, ctx: RequestContext) -> list[list[float]]:
        self.calls += 1
        width = 4 if self.calls == 1 else 3
        return [[0.5] * width for _ in texts]


class RecordingLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, dict[str, object]]] = []

    def info(self, event: str, **fields: object) -> None:
        self.records.append((event, fields))

    warn = info
    error = info


# ----------------------------------------------------------------- happy path


def test_empty_input_calls_no_provider() -> None:
    port = FakeEmbeddingPort()
    assert embed_chunks([], ctx=make_ctx(), port=port, batch_size=8) == []
    assert port.batch_sizes == []


def test_order_is_preserved_and_ids_match() -> None:
    chunks = [make_chunk(index) for index in range(5)]
    port = FakeEmbeddingPort()
    result = embed_chunks(chunks, ctx=make_ctx(), port=port, batch_size=2)
    assert [chunk_id for chunk_id, _ in result] == [chunk.chunk_id for chunk in chunks]
    assert all(len(vector) == 4 for _, vector in result)
    assert port.seen_texts == [chunk.text for chunk in chunks]


def test_batches_follow_the_requested_size() -> None:
    chunks = [make_chunk(index) for index in range(10)]
    port = FakeEmbeddingPort()
    embed_chunks(chunks, ctx=make_ctx(), port=port, batch_size=3)
    assert port.batch_sizes == [3, 3, 3, 1]


def test_batch_size_is_clamped_to_the_hard_cap() -> None:
    chunks = [make_chunk(index) for index in range(embeddings.MAX_BATCH_SIZE + 6)]
    port = FakeEmbeddingPort()
    embed_chunks(chunks, ctx=make_ctx(), port=port, batch_size=10_000)
    assert port.batch_sizes == [embeddings.MAX_BATCH_SIZE, 6]
    assert max(port.batch_sizes) <= embeddings.MAX_BATCH_SIZE


def test_token_heavy_chunks_split_batches() -> None:
    tokens = embeddings.MAX_BATCH_TOKENS // 2 + 1
    chunks = [make_chunk(index, tokens=tokens) for index in range(4)]
    port = FakeEmbeddingPort()
    embed_chunks(chunks, ctx=make_ctx(), port=port, batch_size=32)
    assert port.batch_sizes == [1, 1, 1, 1]


def test_single_oversized_chunk_still_goes_out_alone() -> None:
    chunks = [make_chunk(0, tokens=embeddings.MAX_BATCH_TOKENS * 3)]
    port = FakeEmbeddingPort()
    assert len(embed_chunks(chunks, ctx=make_ctx(), port=port, batch_size=16)) == 1
    assert port.batch_sizes == [1]


def test_same_input_twice_gives_the_same_vectors() -> None:
    chunks = [make_chunk(index) for index in range(6)]
    ctx = make_ctx()
    first = embed_chunks(chunks, ctx=ctx, port=FakeEmbeddingPort(), batch_size=4)
    second = embed_chunks(chunks, ctx=ctx, port=FakeEmbeddingPort(), batch_size=4)
    assert first == second


def test_context_is_passed_through_untouched() -> None:
    ctx = make_ctx()
    port = FakeEmbeddingPort()
    embed_chunks([make_chunk(0)], ctx=ctx, port=port, batch_size=1)
    assert port.contexts == [ctx]


# -------------------------------------------------------------- refusals / caps


def test_batch_size_below_one_raises() -> None:
    with pytest.raises(EmbeddingError):
        embed_chunks([make_chunk(0)], ctx=make_ctx(), port=FakeEmbeddingPort(), batch_size=0)


def test_too_many_chunks_raises_budget_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embeddings, "MAX_CHUNKS_PER_CALL", 2)
    chunks = [make_chunk(index) for index in range(3)]
    with pytest.raises(EmbeddingBudgetError):
        embed_chunks(chunks, ctx=make_ctx(), port=FakeEmbeddingPort(), batch_size=2)


def test_memory_cap_raises_budget_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embeddings, "MAX_VECTOR_BYTES", 16)
    with pytest.raises(EmbeddingBudgetError):
        embed_chunks([make_chunk(0)], ctx=make_ctx(), port=FakeEmbeddingPort(), batch_size=1)


def test_foreign_tenant_chunk_raises_before_any_provider_call() -> None:
    port = FakeEmbeddingPort()
    chunks = [make_chunk(0), make_chunk(1, tenant="t-999")]
    with pytest.raises(TenantIsolationError):
        embed_chunks(chunks, ctx=make_ctx("t-1"), port=port, batch_size=4)
    assert port.batch_sizes == []  # nothing left the worker


def test_duplicate_chunk_id_raises() -> None:
    chunks = [make_chunk(0, chunk_id="c-same"), make_chunk(1, chunk_id="c-same")]
    with pytest.raises(EmbeddingError):
        embed_chunks(chunks, ctx=make_ctx(), port=FakeEmbeddingPort(), batch_size=4)


def test_wrong_vector_count_raises() -> None:
    with pytest.raises(EmbeddingError):
        embed_chunks(
            [make_chunk(0), make_chunk(1)],
            ctx=make_ctx(),
            port=BrokenPort([[0.1, 0.2]]),
            batch_size=4,
        )


def test_non_sequence_response_raises() -> None:
    with pytest.raises(EmbeddingError):
        embed_chunks([make_chunk(0)], ctx=make_ctx(), port=BrokenPort(object()), batch_size=1)


def test_empty_vector_raises() -> None:
    with pytest.raises(EmbeddingError):
        embed_chunks([make_chunk(0)], ctx=make_ctx(), port=BrokenPort([[]]), batch_size=1)


def test_non_finite_component_raises() -> None:
    with pytest.raises(EmbeddingError):
        embed_chunks(
            [make_chunk(0)], ctx=make_ctx(), port=BrokenPort([[0.1, float("nan")]]), batch_size=1
        )


def test_non_numeric_component_raises() -> None:
    with pytest.raises(EmbeddingError):
        embed_chunks([make_chunk(0)], ctx=make_ctx(), port=BrokenPort([["0.1"]]), batch_size=1)


def test_mixed_dimension_raises() -> None:
    chunks = [make_chunk(index) for index in range(4)]
    with pytest.raises(EmbeddingError):
        embed_chunks(chunks, ctx=make_ctx(), port=ShrinkingPort(), batch_size=2)


# ------------------------------------------------------------------- logging

_ALLOWED_LOG_FIELDS = {
    "correlation_id",
    "run_id",
    "tenant_id",
    "corpus_id",
    "batch_index",
    "batch_size",
    "batch_count",
    "chunk_count",
    "dimension",
    "token_total",
    "duration_ms",
}


def test_logs_carry_counters_only_and_never_chunk_text() -> None:
    chunks = [make_chunk(index) for index in range(5)]
    logger = RecordingLogger()
    embed_chunks(chunks, ctx=make_ctx(), port=FakeEmbeddingPort(), batch_size=2, logger=logger)

    events = [event for event, _ in logger.records]
    assert events == [
        "rag.embedding.batch",
        "rag.embedding.batch",
        "rag.embedding.batch",
        "rag.embedding.completed",
    ]
    for _, fields in logger.records:
        assert set(fields) <= _ALLOWED_LOG_FIELDS
        flat = " ".join(str(value) for value in fields.values())
        for chunk in chunks:
            assert chunk.text not in flat
            assert "CONFIDENTIEL" not in flat
        assert all(isinstance(value, (int, float, str)) for value in fields.values())

    _, final = logger.records[-1]
    assert final["chunk_count"] == 5
    assert final["dimension"] == 4
    assert final["token_total"] == 20
    assert final["correlation_id"] == "corr-1"


def test_no_logger_is_allowed() -> None:
    assert embed_chunks([make_chunk(0)], ctx=make_ctx(), port=FakeEmbeddingPort(), batch_size=1)

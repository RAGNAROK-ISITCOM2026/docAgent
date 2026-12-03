"""Batched embedding of chunks through an injected EmbeddingPort; no client is built here."""

from __future__ import annotations

import math
import time
from collections.abc import Iterator, Sequence
from typing import ClassVar

from docagent_shared.context import RequestContext
from docagent_shared.errors import DocAgentError, TenantIsolationError
from docagent_shared.evidence import Chunk
from docagent_shared.ids import ChunkId
from docagent_shared.ports import EmbeddingPort, LoggerPort

__all__ = [
    "MAX_BATCH_SIZE",
    "MAX_BATCH_TOKENS",
    "MAX_CHUNKS_PER_CALL",
    "MAX_VECTOR_BYTES",
    "EmbeddingBudgetError",
    "EmbeddingError",
    "embed_chunks",
]

# One provider request stays small so a slow batch cannot pin the worker.
MAX_BATCH_SIZE = 64
MAX_BATCH_TOKENS = 8_192

# Hard caps for the 768 MB worker: vectors are held in memory until the upsert.
MAX_CHUNKS_PER_CALL = 4_096
MAX_VECTOR_BYTES = 192 * 1024 * 1024

# Pessimistic: a CPython float object plus its list slot, not the 8 bytes of a raw double.
_BYTES_PER_FLOAT = 32


class EmbeddingError(DocAgentError):
    """The embedding port returned something unusable, or the input is inconsistent."""

    code: ClassVar[str] = "embedding_failed"


class EmbeddingBudgetError(EmbeddingError):
    """The call would exceed the worker's chunk or memory budget."""

    code: ClassVar[str] = "embedding_budget_exceeded"


def _batches(chunks: Sequence[Chunk], batch_size: int) -> Iterator[list[Chunk]]:
    """Batch by count and by token total, so one batch cannot become a huge request."""
    current: list[Chunk] = []
    current_tokens = 0
    for chunk in chunks:
        tokens = max(chunk.token_count, 0)
        over_count = len(current) >= batch_size
        over_tokens = bool(current) and current_tokens + tokens > MAX_BATCH_TOKENS
        if over_count or over_tokens:
            yield current
            current, current_tokens = [], 0
        current.append(chunk)
        current_tokens += tokens
    if current:
        yield current


def _validated_vector(vector: object, chunk_id: ChunkId, dimension: int | None) -> list[float]:
    if isinstance(vector, (str, bytes)) or not isinstance(vector, Sequence):
        raise EmbeddingError("embedding is not a sequence of floats", chunk_id=chunk_id)
    values: list[float] = []
    for component in vector:
        if isinstance(component, bool) or not isinstance(component, (int, float)):
            raise EmbeddingError("embedding holds a non-numeric component", chunk_id=chunk_id)
        value = float(component)
        if not math.isfinite(value):
            raise EmbeddingError("embedding holds a non-finite component", chunk_id=chunk_id)
        values.append(value)
    if not values:
        raise EmbeddingError("embedding vector is empty", chunk_id=chunk_id)
    # One dimension per collection: a mixed-dimension index is unusable.
    if dimension is not None and len(values) != dimension:
        raise EmbeddingError(
            "embedding dimension changed mid-run; one dimension per collection",
            chunk_id=chunk_id,
            expected_dimension=dimension,
            received_dimension=len(values),
        )
    return values


def _assert_memory_budget(vector_count: int, dimension: int) -> None:
    projected = vector_count * dimension * _BYTES_PER_FLOAT
    if projected > MAX_VECTOR_BYTES:
        raise EmbeddingBudgetError(
            "embedding result would exceed the worker memory cap",
            projected_bytes=projected,
            cap_bytes=MAX_VECTOR_BYTES,
            vector_count=vector_count,
            dimension=dimension,
        )


def embed_chunks(
    chunks: Sequence[Chunk],
    *,
    ctx: RequestContext,
    port: EmbeddingPort,
    batch_size: int,
    logger: LoggerPort | None = None,
) -> list[tuple[ChunkId, list[float]]]:
    """Embed chunks in input order through the injected port, batched and budget-capped."""
    if batch_size < 1:
        raise EmbeddingError("batch_size must be >= 1")
    effective_batch = min(batch_size, MAX_BATCH_SIZE)

    ordered = list(chunks)
    if len(ordered) > MAX_CHUNKS_PER_CALL:
        raise EmbeddingBudgetError(
            "chunk count exceeds the per-call cap",
            chunk_count=len(ordered),
            chunk_cap=MAX_CHUNKS_PER_CALL,
            correlation_id=ctx.correlation_id,
        )

    seen: set[ChunkId] = set()
    for chunk in ordered:
        if chunk.tenant_id != ctx.tenant_id:
            raise TenantIsolationError(
                "chunk belongs to another tenant; embedding refused",
                chunk_id=chunk.chunk_id,
                correlation_id=ctx.correlation_id,
            )
        if chunk.chunk_id in seen:
            raise EmbeddingError(
                "duplicate chunk_id; the upsert would be ambiguous", chunk_id=chunk.chunk_id
            )
        seen.add(chunk.chunk_id)

    started = time.perf_counter()
    results: list[tuple[ChunkId, list[float]]] = []
    dimension: int | None = None
    batch_index = 0

    for batch in _batches(ordered, effective_batch):
        batch_started = time.perf_counter()
        vectors = port.embed([chunk.text for chunk in batch], ctx=ctx)
        if not isinstance(vectors, Sequence) or len(vectors) != len(batch):
            raise EmbeddingError(
                "embedding port returned the wrong number of vectors",
                expected=len(batch),
                received=len(vectors) if isinstance(vectors, Sequence) else None,
            )
        for chunk, vector in zip(batch, vectors, strict=True):
            values = _validated_vector(vector, chunk.chunk_id, dimension)
            dimension = len(values)
            results.append((chunk.chunk_id, values))
        _assert_memory_budget(len(results), dimension or 0)
        if logger is not None:
            logger.info(
                "rag.embedding.batch",
                correlation_id=ctx.correlation_id,
                run_id=ctx.run_id,
                tenant_id=ctx.tenant_id,
                corpus_id=ctx.corpus_id,
                batch_index=batch_index,
                batch_size=len(batch),
                dimension=dimension,
                token_total=sum(chunk.token_count for chunk in batch),
                duration_ms=round((time.perf_counter() - batch_started) * 1000, 3),
            )
        batch_index += 1

    if logger is not None:
        logger.info(
            "rag.embedding.completed",
            correlation_id=ctx.correlation_id,
            run_id=ctx.run_id,
            tenant_id=ctx.tenant_id,
            corpus_id=ctx.corpus_id,
            chunk_count=len(results),
            batch_count=batch_index,
            dimension=dimension,
            token_total=sum(chunk.token_count for chunk in ordered),
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
        )
    return results

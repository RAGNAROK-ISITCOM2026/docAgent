"""The shared fakes must satisfy the real protocols, or nine workers' suites drift from reality."""

from __future__ import annotations

from docagent_shared.context import RequestContext
from docagent_shared.ports import (
    ClockPort,
    EmbeddingDescriptor,
    EmbeddingPort,
    LoggerPort,
    VectorStorePort,
)

from conftest import FakeEmbeddingPort, FakeLoggerPort, FakeVectorStorePort, FixedClock


def test_the_fake_embedder_is_an_embedding_port(fake_embedder: FakeEmbeddingPort) -> None:
    assert isinstance(fake_embedder, EmbeddingPort)


def test_the_fake_store_is_a_vector_store_port(fake_store: FakeVectorStorePort) -> None:
    assert isinstance(fake_store, VectorStorePort)


def test_the_fake_logger_is_a_logger_port(fake_logger: FakeLoggerPort) -> None:
    assert isinstance(fake_logger, LoggerPort)


def test_the_fixed_clock_is_a_clock_port(fixed_clock: FixedClock) -> None:
    assert isinstance(fixed_clock, ClockPort)


def test_the_fake_embedder_describes_the_model_that_produced_its_vectors(
    fake_embedder: FakeEmbeddingPort,
) -> None:
    descriptor = fake_embedder.describe()
    assert isinstance(descriptor, EmbeddingDescriptor)
    assert descriptor.dimension == fake_embedder.dim


def test_the_declared_dimension_matches_the_vectors_actually_returned(
    fake_embedder: FakeEmbeddingPort, ctx: RequestContext
) -> None:
    descriptor = fake_embedder.describe()
    vectors = fake_embedder.embed(["a", "b"], ctx=ctx)
    assert [len(vector) for vector in vectors] == [descriptor.dimension] * 2


def test_the_fake_embedder_is_deterministic_across_calls(
    fake_embedder: FakeEmbeddingPort, ctx: RequestContext
) -> None:
    assert fake_embedder.embed(["same"], ctx=ctx) == fake_embedder.embed(["same"], ctx=ctx)


def test_the_fixed_clock_does_not_move_on_its_own(fixed_clock: FixedClock) -> None:
    assert fixed_clock.now() == fixed_clock.now()

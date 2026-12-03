"""apply_budget(): both caps, per-document fairness, truncation flag, nonsensical budgets."""

from __future__ import annotations

import pytest
from docagent_shared.errors import RetrievalBudgetError

from rag.budget import apply_budget

from .conftest import scored


def test_rejects_nonsensical_budget() -> None:
    chunks = [scored("c1", "doc-1", "x", 0.5)]
    with pytest.raises(RetrievalBudgetError):
        apply_budget(chunks, max_chunks=0, max_tokens=100)
    with pytest.raises(RetrievalBudgetError):
        apply_budget(chunks, max_chunks=5, max_tokens=0)
    with pytest.raises(RetrievalBudgetError):
        apply_budget(chunks, max_chunks=-1, max_tokens=-1)


def test_empty_input_is_not_truncation() -> None:
    assert apply_budget([], max_chunks=5, max_tokens=100) == ([], False)


def test_everything_fits_is_not_truncated() -> None:
    chunks = [scored(f"c{i}", f"doc-{i}", "x", 0.9 - i / 10, tokens=10) for i in range(3)]
    kept, truncated = apply_budget(chunks, max_chunks=5, max_tokens=100)
    assert len(kept) == 3
    assert truncated is False


def test_chunk_cap_is_enforced() -> None:
    chunks = [scored(f"c{i}", f"doc-{i}", "x", 0.9 - i / 100, tokens=1) for i in range(10)]
    kept, truncated = apply_budget(chunks, max_chunks=3, max_tokens=10_000)
    assert len(kept) == 3
    assert truncated is True


def test_token_cap_is_enforced() -> None:
    chunks = [scored(f"c{i}", f"doc-{i}", "x", 0.9 - i / 100, tokens=40) for i in range(10)]
    kept, truncated = apply_budget(chunks, max_chunks=100, max_tokens=100)
    assert sum(s.chunk.token_count for s in kept) <= 100
    assert len(kept) == 2
    assert truncated is True


def test_single_oversized_chunk_yields_empty_and_truncated() -> None:
    kept, truncated = apply_budget(
        [scored("c1", "doc-1", "x", 0.9, tokens=5_000)], max_chunks=5, max_tokens=100
    )
    assert kept == []
    assert truncated is True


def test_each_document_keeps_its_best_chunk_before_top_up() -> None:
    loud = [scored(f"l{i}", "doc-loud", "x", 0.99 - i / 1000, tokens=10) for i in range(5)]
    quiet = scored("q1", "doc-quiet", "x", 0.10, tokens=10)
    kept, truncated = apply_budget([*loud, quiet], max_chunks=3, max_tokens=10_000)
    documents = {s.chunk.provenance.document_id for s in kept}
    assert documents == {"doc-loud", "doc-quiet"}
    assert truncated is True


def test_document_representative_is_its_highest_scoring_chunk() -> None:
    chunks = [
        scored("a-low", "doc-1", "x", 0.20),
        scored("a-high", "doc-1", "x", 0.80),
        scored("b-mid", "doc-2", "x", 0.50),
    ]
    kept, _ = apply_budget(chunks, max_chunks=2, max_tokens=10_000)
    assert {s.chunk.chunk_id for s in kept} == {"a-high", "b-mid"}


def test_rerank_score_wins_over_vector_score() -> None:
    chunks = [
        scored("c1", "doc-1", "x", 0.10, rerank_score=0.90),
        scored("c2", "doc-2", "x", 0.95, rerank_score=0.10),
    ]
    kept, truncated = apply_budget(chunks, max_chunks=1, max_tokens=10_000)
    assert kept[0].chunk.chunk_id == "c1"
    assert truncated is True
    assert chunks[0].effective_score == 0.90


def test_output_is_sorted_and_deterministic() -> None:
    chunks = [
        scored("c3", "doc-3", "x", 0.30),
        scored("c1", "doc-1", "x", 0.90),
        scored("c2", "doc-2", "x", 0.60),
    ]
    first, _ = apply_budget(chunks, max_chunks=3, max_tokens=10_000)
    second, _ = apply_budget(list(reversed(chunks)), max_chunks=3, max_tokens=10_000)
    assert [s.chunk.chunk_id for s in first] == ["c1", "c2", "c3"]
    assert [s.chunk.chunk_id for s in second] == ["c1", "c2", "c3"]


def test_smaller_chunk_still_fits_after_an_oversized_one() -> None:
    chunks = [
        scored("big", "doc-1", "x", 0.90, tokens=90),
        scored("huge", "doc-2", "x", 0.80, tokens=500),
        scored("small", "doc-3", "x", 0.70, tokens=10),
    ]
    kept, truncated = apply_budget(chunks, max_chunks=10, max_tokens=100)
    assert {s.chunk.chunk_id for s in kept} == {"big", "small"}
    assert truncated is True

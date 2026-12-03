"""Evidence budgeting: hard caps on chunk count and token count, with per-document fairness."""

from __future__ import annotations

from collections.abc import Sequence

from docagent_shared.errors import RetrievalBudgetError
from docagent_shared.evidence import ScoredChunk


def _ranked(chunks: Sequence[ScoredChunk]) -> list[ScoredChunk]:
    # ScoredChunk.effective_score is the shared accessor, so every module ranks identically.
    return sorted(chunks, key=lambda s: (-s.effective_score, s.chunk.chunk_id))


def apply_budget(
    chunks: Sequence[ScoredChunk], *, max_chunks: int, max_tokens: int
) -> tuple[list[ScoredChunk], bool]:
    """Return the chunks that fit both caps, and whether anything was dropped."""
    if max_chunks <= 0 or max_tokens <= 0:
        raise RetrievalBudgetError(
            "evidence budget must be positive",
            max_chunks=max_chunks,
            max_tokens=max_tokens,
        )
    if not chunks:
        return [], False

    ranked = _ranked(chunks)

    # Pass 1: the best chunk of each document first, so a budget cut cannot erase a
    # document's only evidence. Documents are visited by their best chunk's score.
    best_per_document: dict[str, ScoredChunk] = {}
    for scored in ranked:
        best_per_document.setdefault(scored.chunk.provenance.document_id, scored)

    kept: list[ScoredChunk] = []
    kept_ids: set[str] = set()
    tokens = 0

    def take(candidate: ScoredChunk) -> bool:
        nonlocal tokens
        if len(kept) >= max_chunks or candidate.chunk.chunk_id in kept_ids:
            return False
        if tokens + candidate.chunk.token_count > max_tokens:
            return False  # a smaller candidate may still fit, so keep scanning
        kept.append(candidate)
        kept_ids.add(candidate.chunk.chunk_id)
        tokens += candidate.chunk.token_count
        return True

    for scored in best_per_document.values():
        if len(kept) >= max_chunks:
            break
        take(scored)

    # Pass 2: top up by score with whatever still fits.
    for scored in ranked:
        if len(kept) >= max_chunks:
            break
        take(scored)

    return _ranked(kept), len(kept) < len(chunks)

"""CPU-only, deterministic reranking of retrieved chunks — no model, no network."""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Sequence

from docagent_shared.evidence import ScoredChunk
from docagent_shared.ports import LoggerPort
from docagent_shared.subject import Subject

# The VPS has 0 GPU and a 768 MB worker budget, so the four signals below are lexical and
# structural: relevance comes mostly from the vector score, then from agreement with the
# subject's own entities, then from document diversity, then from provenance completeness.
WEIGHT_VECTOR = 0.45
WEIGHT_LEXICAL = 0.30
WEIGHT_DIVERSITY = 0.15
WEIGHT_PROVENANCE = 0.10

# Each extra chunk from an already-represented document is worth DIVERSITY_DECAY times the
# previous one, so one verbose document cannot monopolise the pack.
DIVERSITY_DECAY = 0.6

# Provenance fields are already type-enforced non-empty, so the remaining signal is whether the
# citation is strong enough to verify: a placeholder hash cannot be checked against the store.
MIN_CITABLE_HASH_LENGTH = 16

_SCORE_PRECISION = 6

_ARABIC_DIACRITICS = re.compile(r"[ً-ٰٟـ]")
_ALEF_FORMS = str.maketrans(
    {"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}
)
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def normalise_for_match(text: str) -> str:
    """Case- and diacritic-insensitive form used for lexical matching only."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _ARABIC_DIACRITICS.sub("", folded).translate(_ALEF_FORMS)


def _lexical_overlap(text: str, entities: Sequence[str]) -> float:
    if not entities:
        return 0.0
    normalised = normalise_for_match(text)
    present = frozenset(_WORD.findall(normalised))
    hits = 0
    for entity in entities:
        term = normalise_for_match(entity).strip()
        if not term:
            continue
        parts = _WORD.findall(term)
        # Multi-word entities must appear as a phrase; single words match a whole token.
        if len(parts) > 1:
            hits += 1 if " ".join(parts) in normalised else 0
        elif parts:
            hits += 1 if parts[0] in present else 0
    return hits / len(entities)


def _provenance_completeness(scored: ScoredChunk) -> float:
    provenance = scored.chunk.provenance
    checks = (
        len(provenance.content_hash.strip()) >= MIN_CITABLE_HASH_LENGTH,
        bool(provenance.version_id.strip()),
        bool(provenance.block_id.strip()),
        provenance.page >= 1,
    )
    return sum(checks) / len(checks)


def _normalised_vector_scores(chunks: Sequence[ScoredChunk]) -> list[float]:
    scores = [scored.score for scored in chunks]
    low, high = min(scores), max(scores)
    if high - low <= 0.0:
        return [1.0] * len(scores)  # a flat candidate set carries no vector signal
    return [(score - low) / (high - low) for score in scores]


def rerank(
    chunks: Sequence[ScoredChunk], subject: Subject, *, logger: LoggerPort
) -> list[ScoredChunk]:
    """Score candidates on explainable CPU signals; writes rerank_score, never touches score."""
    if not chunks:
        return []

    started = time.monotonic()
    vectors = _normalised_vector_scores(chunks)
    lexical = [_lexical_overlap(scored.chunk.text, subject.entities) for scored in chunks]
    provenance = [_provenance_completeness(scored) for scored in chunks]

    base = [
        WEIGHT_VECTOR * vectors[i] + WEIGHT_LEXICAL * lexical[i] + WEIGHT_PROVENANCE * provenance[i]
        for i in range(len(chunks))
    ]
    # Diversity rank is taken on the base order so the decay itself stays deterministic.
    order = sorted(range(len(chunks)), key=lambda i: (-base[i], chunks[i].chunk.chunk_id))
    seen: dict[str, int] = {}
    diversity = [0.0] * len(chunks)
    for i in order:
        document_id = chunks[i].chunk.provenance.document_id
        occurrence = seen.get(document_id, 0)
        seen[document_id] = occurrence + 1
        diversity[i] = DIVERSITY_DECAY**occurrence

    # Rebuilt rather than model_copy'd, so ScoredChunk re-validates the score it is given.
    reranked = [
        ScoredChunk(
            chunk=chunks[i].chunk,
            score=chunks[i].score,
            rerank_score=round(base[i] + WEIGHT_DIVERSITY * diversity[i], _SCORE_PRECISION),
        )
        for i in range(len(chunks))
    ]
    reranked.sort(key=lambda scored: (-(scored.rerank_score or 0.0), scored.chunk.chunk_id))

    logger.info(
        "rag.rerank.completed",
        candidate_count=len(chunks),
        distinct_documents=len(seen),
        entity_count=len(subject.entities),
        top_rerank_score=reranked[0].rerank_score,
        duration_ms=round((time.monotonic() - started) * 1000, 3),
    )
    return reranked

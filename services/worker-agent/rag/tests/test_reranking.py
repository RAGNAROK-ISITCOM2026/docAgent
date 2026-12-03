"""rerank(): determinism, diversity, explainable signals, no text in logs."""

from __future__ import annotations

import pytest
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent

from rag.reranking import (
    DIVERSITY_DECAY,
    WEIGHT_DIVERSITY,
    WEIGHT_LEXICAL,
    WEIGHT_PROVENANCE,
    WEIGHT_VECTOR,
    rerank,
)

from .conftest import STRONG_HASH, WEAK_HASH, RecordingLogger, scored


def test_weights_sum_to_one() -> None:
    total = WEIGHT_VECTOR + WEIGHT_LEXICAL + WEIGHT_DIVERSITY + WEIGHT_PROVENANCE
    assert total == pytest.approx(1.0)
    assert 0.0 < DIVERSITY_DECAY < 1.0


def test_empty_input_returns_empty(subject: Subject, logger: RecordingLogger) -> None:
    assert rerank([], subject, logger=logger) == []
    assert logger.records == []


def test_is_deterministic(subject: Subject, logger: RecordingLogger) -> None:
    chunks = [
        scored("c1", "doc-1", "obligations de paiement du contrat", 0.90),
        scored("c2", "doc-1", "clause de resiliation", 0.88),
        scored("c3", "doc-2", "le paiement est mensuel", 0.70),
        scored("c4", "doc-3", "annexe technique", 0.50),
    ]
    first = rerank(chunks, subject, logger=logger)
    second = rerank(list(reversed(chunks)), subject, logger=logger)
    assert [s.chunk.chunk_id for s in first] == [s.chunk.chunk_id for s in second]
    assert [s.rerank_score for s in first] == [s.rerank_score for s in second]


def test_ties_break_on_chunk_id(subject: Subject, logger: RecordingLogger) -> None:
    chunks = [
        scored("c-b", "doc-1", "texte neutre", 0.5),
        scored("c-a", "doc-2", "texte neutre", 0.5),
    ]
    out = rerank(chunks, subject, logger=logger)
    assert [s.chunk.chunk_id for s in out] == ["c-a", "c-b"]


def test_original_score_is_untouched(subject: Subject, logger: RecordingLogger) -> None:
    chunks = [scored("c1", "doc-1", "contrat", 0.42)]
    out = rerank(chunks, subject, logger=logger)
    assert out[0].score == 0.42
    assert out[0].rerank_score is not None


def test_lexical_overlap_lifts_entity_matches(subject: Subject, logger: RecordingLogger) -> None:
    chunks = [
        scored("c1", "doc-1", "obligations de paiement du contrat", 0.60),
        scored("c2", "doc-2", "plan de salle et mobilier", 0.60),
    ]
    out = rerank(chunks, subject, logger=logger)
    assert out[0].chunk.chunk_id == "c1"


def test_lexical_match_ignores_arabic_diacritics_and_case(logger: RecordingLogger) -> None:
    subject = Subject(
        text="?",
        language="ar",
        intent=SubjectIntent.EXTRACT,
        domain=SubjectDomain.LEGAL,
        entities=("عقد",),
        confidence=0.7,
    )
    chunks = [
        scored("c1", "doc-1", "العَقْد موقع عقد", 0.50),
        scored("c2", "doc-2", "ملحق فني", 0.50),
    ]
    out = rerank(chunks, subject, logger=logger)
    assert out[0].chunk.chunk_id == "c1"
    assert (out[0].rerank_score or 0) > (out[1].rerank_score or 0)


TEXT = "obligations de paiement du contrat"


def test_diversity_interleaves_equally_scored_documents(
    subject: Subject, logger: RecordingLogger
) -> None:
    chunks = [scored(f"a{i}", "doc-a", TEXT, 0.5) for i in range(3)]
    chunks += [scored(f"b{i}", "doc-b", TEXT, 0.5) for i in range(3)]
    documents = [s.chunk.provenance.document_id for s in rerank(chunks, subject, logger=logger)]
    assert documents == ["doc-a", "doc-b", "doc-a", "doc-b", "doc-a", "doc-b"]


def test_diversity_lifts_a_quiet_document_above_a_verbose_one(
    subject: Subject, logger: RecordingLogger
) -> None:
    verbose = [scored(f"c{i}", "doc-loud", TEXT, 0.95 - i / 100) for i in range(5)]
    quiet = scored("c-quiet", "doc-quiet", TEXT, 0.90)
    out = rerank([*verbose, quiet], subject, logger=logger)
    documents = [s.chunk.provenance.document_id for s in out]
    assert documents[0] == "doc-loud"  # the best chunk still wins
    assert documents[-1] == "doc-loud"  # the quiet document is not pushed last


def test_decay_is_applied_per_document(subject: Subject, logger: RecordingLogger) -> None:
    chunks = [scored(f"a{i}", "doc-a", TEXT, 0.5) for i in range(2)]
    out = rerank(chunks, subject, logger=logger)
    first, second = (s.rerank_score or 0.0 for s in out)
    assert first - second == pytest.approx(WEIGHT_DIVERSITY * (1 - DIVERSITY_DECAY))


def test_weak_provenance_is_penalised(subject: Subject, logger: RecordingLogger) -> None:
    chunks = [
        scored("c1", "doc-1", "contrat", 0.70, content_hash=STRONG_HASH),
        scored("c2", "doc-2", "contrat", 0.70, content_hash=WEAK_HASH),
    ]
    out = rerank(chunks, subject, logger=logger)
    assert out[0].chunk.chunk_id == "c1"
    assert (out[0].rerank_score or 0) > (out[1].rerank_score or 0)


def test_flat_vector_scores_do_not_break_normalisation(
    subject: Subject, logger: RecordingLogger
) -> None:
    chunks = [scored("c1", "doc-1", "contrat", 0.5), scored("c2", "doc-2", "contrat", 0.5)]
    out = rerank(chunks, subject, logger=logger)
    assert all(s.rerank_score is not None for s in out)


def test_logs_carry_no_subject_or_chunk_text(subject: Subject, logger: RecordingLogger) -> None:
    rerank([scored("c1", "doc-1", "obligations secretes du contrat", 0.9)], subject, logger=logger)
    assert len(logger.records) == 1
    _, event, fields = logger.records[0]
    assert event == "rag.rerank.completed"
    serialised = repr(fields)
    assert "obligations" not in serialised
    assert subject.text not in serialised
    assert all(isinstance(v, (int, float)) for v in fields.values())

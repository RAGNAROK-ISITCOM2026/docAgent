"""Unit tests for rag.chunking: boundaries, FR/AR sentences, provenance, determinism."""

from __future__ import annotations

from itertools import pairwise

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import TenantIsolationError
from docagent_shared.evidence import Sensitivity
from docagent_shared.ids import CorrelationId, DocumentId, RunId, TenantId, VersionId

from rag import chunking
from rag.chunking import (
    BlockKind,
    ChunkingError,
    DocumentBlock,
    chunk_document,
    estimate_tokens,
    split_sentences,
)

FR_TEXT = (
    "Le prestataire fournit le service decrit a l'article 2. "
    "Le client paie la facture dans un delai de trente jours. "
    "Un retard de paiement entraine une penalite de dix pour cent. "
    "Le contrat prend fin le trente et un decembre. "
    "Chaque partie conserve une copie signee du document."
)
AR_TEXT = "هذا المستند يتعلق بالعقد. ما هي الالتزامات؟ الطرف الأول يدفع المبلغ كاملا۔"
MIXED_TEXT = f"Le contrat est signe. {AR_TEXT} La clause trois s'applique."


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


def make_block(
    text: str,
    *,
    page: int = 1,
    block_id: str = "b-1",
    tenant: str = "t-1",
    kind: BlockKind = BlockKind.PARAGRAPH,
    heading: str | None = None,
    sensitivity: Sensitivity | None = None,
    content_hash: str = "h-abc",
) -> DocumentBlock:
    return DocumentBlock(
        tenant_id=TenantId(tenant),
        document_id=DocumentId("doc-1"),
        version_id=VersionId("v-1"),
        content_hash=content_hash,
        page=page,
        block_id=block_id,
        text=text,
        heading=heading,
        kind=kind,
        sensitivity=sensitivity,
    )


class RecordingLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, dict[str, object]]] = []

    def info(self, event: str, **fields: object) -> None:
        self.records.append((event, fields))

    warn = info
    error = info


# ------------------------------------------------------------------ token estimator


def test_estimate_tokens_is_zero_for_blank_text() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("   \n\t ") == 0


def test_estimate_tokens_rounds_each_word_up() -> None:
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2  # documented upward bias


def test_estimate_tokens_is_denser_for_arabic_than_latin() -> None:
    arabic = "بالعقد"  # 6 letters
    assert estimate_tokens(arabic) == 3
    assert estimate_tokens("abcdef") == 2


def test_estimate_tokens_is_deterministic() -> None:
    assert estimate_tokens(MIXED_TEXT) == estimate_tokens(MIXED_TEXT)


# ------------------------------------------------------------------ sentence split


def test_split_sentences_french() -> None:
    assert len(split_sentences(FR_TEXT)) == 5


def test_split_sentences_arabic_punctuation() -> None:
    pieces = split_sentences(AR_TEXT)
    assert len(pieces) == 3
    assert pieces[1].endswith("؟")  # Arabic question mark
    assert pieces[2].endswith("۔")  # Arabic full stop


def test_split_sentences_keeps_abbreviations_and_decimals_whole() -> None:
    text = "M. Dupont a signe le contrat. La valeur est 3.14 pour l'art. 5. Fin."
    pieces = split_sentences(text)
    assert pieces[0] == "M. Dupont a signe le contrat."
    assert "3.14" in pieces[1]
    assert pieces[-1] == "Fin."


def test_split_sentences_mixed_french_arabic() -> None:
    pieces = split_sentences(MIXED_TEXT)
    assert pieces[0] == "Le contrat est signe."
    assert len(pieces) == 5


def test_split_sentences_preserves_every_character_in_order() -> None:
    pieces = split_sentences(MIXED_TEXT)
    assert " ".join(pieces).split() == MIXED_TEXT.split()


# -------------------------------------------------------------------- chunking


def test_empty_input_returns_no_chunks() -> None:
    assert chunk_document([], ctx=make_ctx(), max_tokens=100, overlap_tokens=0) == []


def test_blank_block_yields_no_chunk() -> None:
    chunks = chunk_document(
        [make_block("   \n  ")], ctx=make_ctx(), max_tokens=100, overlap_tokens=0
    )
    assert chunks == []


def test_small_block_becomes_one_chunk_with_full_provenance() -> None:
    chunks = chunk_document(
        [make_block("Le contrat est signe.")], ctx=make_ctx(), max_tokens=100, overlap_tokens=0
    )
    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.tenant_id == "t-1"
    assert chunk.text == "Le contrat est signe."
    assert chunk.token_count == estimate_tokens(chunk.text)
    assert chunk.provenance.document_id == "doc-1"
    assert chunk.provenance.version_id == "v-1"
    assert chunk.provenance.content_hash == "h-abc"
    assert chunk.provenance.page == 1
    assert chunk.provenance.block_id == "b-1"
    assert chunk.chunk_id


def test_unknown_sensitivity_is_treated_as_sensitive() -> None:
    chunks = chunk_document(
        [make_block("Texte.")], ctx=make_ctx(), max_tokens=100, overlap_tokens=0
    )
    assert chunks[0].sensitivity == Sensitivity("sensitive")


def test_declared_sensitivity_is_kept() -> None:
    chunks = chunk_document(
        [make_block("Texte.", sensitivity=Sensitivity("public"))],
        ctx=make_ctx(),
        max_tokens=100,
        overlap_tokens=0,
    )
    assert chunks[0].sensitivity == Sensitivity("public")


def test_oversized_block_splits_on_sentence_boundaries() -> None:
    chunks = chunk_document([make_block(FR_TEXT)], ctx=make_ctx(), max_tokens=20, overlap_tokens=0)
    assert len(chunks) > 1
    assert all(chunk.token_count <= 20 for chunk in chunks)
    assert all(chunk.text.endswith(".") for chunk in chunks)


def test_no_sentence_is_split_when_it_fits() -> None:
    chunks = chunk_document([make_block(FR_TEXT)], ctx=make_ctx(), max_tokens=20, overlap_tokens=0)
    joined = " ".join(chunk.text for chunk in chunks)
    for sentence in split_sentences(FR_TEXT):
        assert sentence in joined


def test_text_order_is_preserved_without_overlap() -> None:
    chunks = chunk_document(
        [make_block(MIXED_TEXT)], ctx=make_ctx(), max_tokens=12, overlap_tokens=0
    )
    rebuilt = " ".join(chunk.text for chunk in chunks)
    assert rebuilt.split() == MIXED_TEXT.split()  # RTL text is sliced, never reordered


def test_overlap_repeats_whole_trailing_sentences() -> None:
    chunks = chunk_document([make_block(FR_TEXT)], ctx=make_ctx(), max_tokens=40, overlap_tokens=20)
    assert len(chunks) > 1
    sentences = split_sentences(FR_TEXT)
    for previous, following in pairwise(chunks):
        shared = [s for s in sentences if s in previous.text and s in following.text]
        assert shared, "overlap must carry at least one whole sentence"
    assert all(chunk.token_count <= 40 for chunk in chunks)


def test_overlap_is_skipped_when_no_whole_sentence_fits_the_budget() -> None:
    chunks = chunk_document([make_block(FR_TEXT)], ctx=make_ctx(), max_tokens=40, overlap_tokens=5)
    # Every sentence here is larger than the overlap budget: overlap never cuts a sentence.
    texts = [chunk.text for chunk in chunks]
    for sentence in split_sentences(FR_TEXT):
        assert sum(sentence in text for text in texts) == 1


def test_sentence_longer_than_max_tokens_splits_on_word_boundaries() -> None:
    long_sentence = " ".join(f"mot{index}" for index in range(60))
    chunks = chunk_document(
        [make_block(long_sentence)], ctx=make_ctx(), max_tokens=10, overlap_tokens=0
    )
    assert len(chunks) > 1
    assert all(chunk.token_count <= 10 for chunk in chunks)
    rebuilt = " ".join(chunk.text for chunk in chunks)
    assert rebuilt.split() == long_sentence.split()  # no word was cut in half


def test_oversized_arabic_block_splits_without_reordering() -> None:
    chunks = chunk_document([make_block(AR_TEXT)], ctx=make_ctx(), max_tokens=8, overlap_tokens=0)
    assert len(chunks) > 1
    rebuilt = " ".join(chunk.text for chunk in chunks)
    assert rebuilt.split() == AR_TEXT.split()


def test_chunks_never_merge_across_pages_or_blocks() -> None:
    blocks = [
        make_block("Premiere page.", page=1, block_id="b-1"),
        make_block("Deuxieme page.", page=2, block_id="b-2"),
        make_block("Encore page deux.", page=2, block_id="b-3"),
    ]
    chunks = chunk_document(blocks, ctx=make_ctx(), max_tokens=500, overlap_tokens=0)
    assert len(chunks) == 3
    assert [chunk.provenance.page for chunk in chunks] == [1, 2, 2]
    assert [chunk.provenance.block_id for chunk in chunks] == ["b-1", "b-2", "b-3"]


def test_table_is_split_between_rows_only() -> None:
    rows = [
        "Article | Montant | TVA",
        "Ligne un | 100 | 20",
        "Ligne deux | 200 | 40",
        "Ligne trois | 300 | 60",
    ]
    block = make_block("\n".join(rows), kind=BlockKind.TABLE)
    chunks = chunk_document([block], ctx=make_ctx(), max_tokens=12, overlap_tokens=0)
    assert len(chunks) > 1
    for chunk in chunks:
        for line in chunk.text.splitlines():
            assert line in rows


def test_table_that_fits_stays_whole() -> None:
    table = "a | b\nc | d"
    chunks = chunk_document(
        [make_block(table, kind=BlockKind.TABLE)],
        ctx=make_ctx(),
        max_tokens=100,
        overlap_tokens=0,
    )
    assert len(chunks) == 1
    assert chunks[0].text == table


def test_heading_block_is_its_own_chunk() -> None:
    blocks = [
        make_block("Article 2 - Obligations", block_id="h-1", kind=BlockKind.HEADING),
        make_block("Le prestataire fournit le service.", block_id="b-2", heading="Article 2"),
    ]
    chunks = chunk_document(blocks, ctx=make_ctx(), max_tokens=200, overlap_tokens=0)
    assert [chunk.provenance.block_id for chunk in chunks] == ["h-1", "b-2"]


# ------------------------------------------------------------------- determinism


def test_same_input_twice_gives_identical_chunk_ids() -> None:
    blocks = [make_block(FR_TEXT), make_block(AR_TEXT, page=2, block_id="b-2")]
    first = chunk_document(blocks, ctx=make_ctx(), max_tokens=25, overlap_tokens=5)
    second = chunk_document(blocks, ctx=make_ctx(), max_tokens=25, overlap_tokens=5)
    assert [chunk.chunk_id for chunk in first] == [chunk.chunk_id for chunk in second]
    assert [chunk.text for chunk in first] == [chunk.text for chunk in second]


def test_chunk_id_is_scoped_to_the_tenant() -> None:
    text = "Le contrat est signe."
    one = chunk_document(
        [make_block(text, tenant="t-1")], ctx=make_ctx("t-1"), max_tokens=50, overlap_tokens=0
    )
    two = chunk_document(
        [make_block(text, tenant="t-2")], ctx=make_ctx("t-2"), max_tokens=50, overlap_tokens=0
    )
    assert one[0].chunk_id != two[0].chunk_id


def test_chunk_id_changes_with_content_hash() -> None:
    text = "Le contrat est signe."
    one = chunk_document(
        [make_block(text, content_hash="h-1")], ctx=make_ctx(), max_tokens=50, overlap_tokens=0
    )
    two = chunk_document(
        [make_block(text, content_hash="h-2")], ctx=make_ctx(), max_tokens=50, overlap_tokens=0
    )
    assert one[0].chunk_id != two[0].chunk_id


# ----------------------------------------------------------- isolation and refusal


def test_block_from_another_tenant_raises() -> None:
    with pytest.raises(TenantIsolationError):
        chunk_document(
            [make_block("Texte.", tenant="t-999")],
            ctx=make_ctx("t-1"),
            max_tokens=50,
            overlap_tokens=0,
        )


def test_empty_provenance_field_raises() -> None:
    with pytest.raises(ChunkingError):
        chunk_document(
            [make_block("Texte.", content_hash="   ")],
            ctx=make_ctx(),
            max_tokens=50,
            overlap_tokens=0,
        )


def test_empty_block_id_raises() -> None:
    with pytest.raises(ChunkingError):
        chunk_document(
            [make_block("Texte.", block_id="")], ctx=make_ctx(), max_tokens=50, overlap_tokens=0
        )


def test_invalid_budget_parameters_raise() -> None:
    ctx = make_ctx()
    with pytest.raises(ChunkingError):
        chunk_document([], ctx=ctx, max_tokens=0, overlap_tokens=0)
    with pytest.raises(ChunkingError):
        chunk_document([], ctx=ctx, max_tokens=10, overlap_tokens=10)
    with pytest.raises(ChunkingError):
        chunk_document([], ctx=ctx, max_tokens=10, overlap_tokens=-1)


def test_chunk_cap_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunking, "MAX_CHUNKS_PER_DOCUMENT", 2)
    with pytest.raises(ChunkingError):
        chunk_document([make_block(FR_TEXT)], ctx=make_ctx(), max_tokens=10, overlap_tokens=0)


# ------------------------------------------------------------------------ logging


def test_logger_receives_counts_only() -> None:
    logger = RecordingLogger()
    block = make_block(FR_TEXT)
    chunk_document([block], ctx=make_ctx(), max_tokens=20, overlap_tokens=0, logger=logger)
    assert len(logger.records) == 1
    event, fields = logger.records[0]
    assert event == "rag.chunking.completed"
    chunk_count = fields["chunk_count"]
    assert isinstance(chunk_count, int)
    assert chunk_count > 0
    assert fields["correlation_id"] == "corr-1"
    assert fields["strategy_id"] == chunking.CHUNKING_STRATEGY_ID
    flat = " ".join(str(value) for value in fields.values())
    for word in (word for word in FR_TEXT.split() if len(word) > 5):
        assert word not in flat  # no document content in logs, ever

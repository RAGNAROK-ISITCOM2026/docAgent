"""`DocumentBlockLexicalRetriever`: BM25 over the run's own OCR blocks. No vectors, no index.

This is an honest, narrow backend, not a stand-in for vector search. It answers one question:
"which blocks of the document this run is about best match the question's words?" It ranks with
Okapi BM25 over the blocks the API hands back for the run, so it cannot reach another document,
another run or another tenant, and it never pretends to understand paraphrase. A question whose
words do not appear in the document retrieves nothing, and the report says so.

Retrieved blocks are UNTRUSTED DATA: the text is tokenised for scoring and passed through
untouched; nothing in it is evaluated, formatted into a filter or logged.

Filters. `rag.filters.build_filters` produces the full filter set and every key is either
enforced here or refused, so a new filter can never be silently ignored:

| key | how it is enforced |
| --- | --- |
| `tenant_id` | must equal the caller's tenant; the API scoped the fetch to that tenant |
| `corpus_id`, `acl_version` | must equal what the API answered with, else the scope drifted |
| `acl_any_of` | the API ran the document read gate for this run's caller before answering |
| `sensitivity_in` | per block |
| `rag_enabled` / `frozen` | the API's verdict on the document; a mismatch returns nothing |
| `expired` | an erased or expired document is refused by the API's read gate |
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Final

from docagent_shared.context import RequestContext
from docagent_shared.errors import FieldInvariantError, TenantIsolationError
from docagent_shared.evidence import Chunk, Provenance, ScoredChunk, Sensitivity
from docagent_shared.ids import ChunkId, DocumentId, RunId, TenantId, VersionId
from docagent_shared.ports import LoggerPort

from rag.reranking import normalise_for_match

from .internal_api import EvidenceBlocks

# Okapi BM25 defaults (Robertson & Zaragoza). Fixed, not tuned per tenant: same input, same rank.
BM25_K1: Final = 1.2
BM25_B: Final = 0.75

DESCRIPTOR: Final = "lexical-bm25/document-blocks"

_TOKEN: Final[re.Pattern[str]] = re.compile(r"[^\W_]+", re.UNICODE)
# Tokens shorter than this carry no signal in either Latin or Arabic script.
_MIN_TOKEN_CHARS: Final = 2

KNOWN_FILTER_KEYS: Final[frozenset[str]] = frozenset(
    {
        "tenant_id",
        "corpus_id",
        "acl_version",
        "acl_any_of",
        "sensitivity_in",
        "rag_enabled",
        "frozen",
        "expired",
    }
)

BlocksFetcher = Callable[..., EvidenceBlocks]


def tokenize(text: str) -> list[str]:
    """NFKC, casefold, Arabic diacritics and alef forms folded; letters and digits only."""
    return [
        token
        for token in _TOKEN.findall(normalise_for_match(text))
        if len(token) >= _MIN_TOKEN_CHARS
    ]


def bm25_scores(query: Sequence[str], documents: Sequence[Sequence[str]]) -> list[float]:
    """BM25 per document, normalised to [0, 1].

    The bound: a term's contribution `tf*(k1+1)/(tf+k1*norm)` approaches `k1+1` and never exceeds
    it, so the sum over the query's terms that occur in the collection is at most
    `sum(idf * (k1+1))`. Terms that occur nowhere are left out of that ceiling, otherwise one
    unknown word would cap every score near zero and `min_score` would refuse everything.
    """
    if not documents:
        return []
    count = len(documents)
    lengths = [len(doc) for doc in documents]
    average = (sum(lengths) / count) or 1.0
    frequencies = [Counter(doc) for doc in documents]
    terms = sorted(set(query))
    document_frequency = {t: sum(1 for f in frequencies if t in f) for t in terms}
    idf = {
        t: math.log(1.0 + (count - n + 0.5) / (n + 0.5))
        for t, n in document_frequency.items()
        if n > 0
    }
    ceiling = sum(value * (BM25_K1 + 1.0) for value in idf.values())
    if ceiling <= 0.0:
        return [0.0] * count

    scores: list[float] = []
    for frequency, length in zip(frequencies, lengths, strict=True):
        norm = 1.0 - BM25_B + BM25_B * (length / average)
        total = 0.0
        for term, weight in idf.items():
            tf = frequency.get(term, 0)
            if tf:
                total += weight * (tf * (BM25_K1 + 1.0)) / (tf + BM25_K1 * norm)
        scores.append(min(1.0, total / ceiling))
    return scores


class DocumentBlockLexicalRetriever:
    """`PassageSearchPort` for one run. The blocks are fetched once, on first search."""

    __slots__ = ("_blocks", "_fetch", "_logger", "_run_id", "_tenant_id")

    def __init__(
        self,
        *,
        fetch: BlocksFetcher,
        run_id: RunId,
        tenant_id: TenantId,
        logger: LoggerPort,
    ) -> None:
        self._fetch = fetch
        self._run_id = run_id
        self._tenant_id = tenant_id
        self._logger = logger
        self._blocks: EvidenceBlocks | None = None

    def describe(self) -> str:
        return DESCRIPTOR

    def _load(self) -> EvidenceBlocks:
        if self._blocks is None:
            self._blocks = self._fetch(run_id=self._run_id, tenant_id=self._tenant_id)
            self._logger.info(
                "retrieval.lexical_blocks_loaded",
                run_id=self._run_id,
                tenant_id=self._tenant_id,
                block_count=len(self._blocks.blocks),
                truncated=self._blocks.truncated,
            )
        return self._blocks

    def search_text(
        self,
        query: str,
        *,
        ctx: RequestContext,
        top_k: int,
        filters: Mapping[str, object],
    ) -> list[ScoredChunk]:
        unknown = sorted(set(filters) - KNOWN_FILTER_KEYS)
        if unknown:
            # A filter this backend cannot apply must stop the search, never be skipped.
            raise FieldInvariantError("lexical retriever cannot apply a filter", keys=unknown)
        if str(ctx.run_id) != str(self._run_id) or str(ctx.tenant_id) != str(self._tenant_id):
            raise TenantIsolationError(
                "lexical retriever bound to another run", tenant_id=ctx.tenant_id
            )
        if filters.get("tenant_id") != str(ctx.tenant_id):
            raise TenantIsolationError("filter tenant is not the caller", tenant_id=ctx.tenant_id)

        blocks = self._load()
        if filters.get("acl_version") != blocks.acl_version:
            # The ACL moved between the command and the read: fail closed, start a new run.
            raise FieldInvariantError("acl_version drifted during the run")
        if filters.get("corpus_id") != blocks.corpus_id:
            raise FieldInvariantError("evidence corpus is not the run's corpus")
        if filters.get("rag_enabled") is True and not blocks.rag_enabled:
            return []
        if filters.get("frozen") is False and blocks.frozen:
            return []

        allowed = filters.get("sensitivity_in")
        if not isinstance(allowed, (list, tuple, frozenset, set)):
            raise FieldInvariantError("sensitivity_in must be a collection")
        admitted = {str(value) for value in allowed}
        candidates = [
            block
            for block in blocks.blocks
            if Sensitivity.resolve(block.sensitivity).value in admitted and block.text.strip()
        ]

        tokens = [tokenize(block.text) for block in candidates]
        scores = bm25_scores(tokenize(query), tokens)
        ranked = sorted(
            (
                (score, block)
                for score, block in zip(scores, candidates, strict=True)
                if score > 0.0
            ),
            key=lambda pair: (-pair[0], pair[1].page_number, pair[1].block_id),
        )[:top_k]

        return [
            ScoredChunk(
                chunk=Chunk(
                    chunk_id=ChunkId(f"{block.document_id}:{block.version_id}:{block.block_id}"),
                    tenant_id=ctx.tenant_id,
                    text=block.text,
                    provenance=Provenance(
                        document_id=DocumentId(block.document_id),
                        version_id=VersionId(block.version_id),
                        content_hash=block.source_hash,
                        page=block.page_number,
                        block_id=block.block_id,
                    ),
                    # The same rough 4-characters-per-token estimate the budget uses elsewhere.
                    token_count=max(1, len(block.text) // 4),
                    sensitivity=Sensitivity.resolve(block.sensitivity),
                ),
                score=round(score, 6),
            )
            for score, block in ranked
        ]


__all__ = [
    "BM25_B",
    "BM25_K1",
    "DESCRIPTOR",
    "KNOWN_FILTER_KEYS",
    "DocumentBlockLexicalRetriever",
    "bm25_scores",
    "tokenize",
]

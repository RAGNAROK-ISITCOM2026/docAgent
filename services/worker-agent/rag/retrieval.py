"""Filtered retrieval: check ACL -> build filters -> search -> re-check the results."""

# Retrieved passages are UNTRUSTED DATA. Nothing in a returned chunk is ever interpreted as an
# instruction: this module never evaluates chunk text, never formats a string with it, never
# dispatches on it, and never lets a chunk change a filter, a threshold or a budget. Chunk text
# passes through untouched and is never logged.

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from typing import Final, cast

from docagent_shared.context import RequestContext
from docagent_shared.errors import (
    FieldInvariantError,
    RetrievalBudgetError,
    TenantIsolationError,
)
from docagent_shared.evidence import ScoredChunk, Sensitivity
from docagent_shared.ports import EmbeddingPort, LoggerPort, PassageSearchPort, VectorStorePort
from docagent_shared.subject import Subject

from .filters import CorpusPolicy, build_filters, require_retrieval_access

MAX_TOP_K: Final[int] = 100  # VPS budget: one retrieval must not monopolise the worker

# A SectionSpec.evidence_query is a static i18n key, not a question. Searching for one matches
# nothing, so it would return zero evidence with no error at all.
_UNRESOLVED_QUERY_KEY: Final[re.Pattern[str]] = re.compile(r"^structurer\.query\.")


def assert_tenant_isolation(chunks: Sequence[ScoredChunk], ctx: RequestContext) -> None:
    """Raise TenantIsolationError if any chunk carries a tenant_id other than the caller's."""
    # Raise, never filter-and-continue: a foreign chunk proves the in-search filter did not hold,
    # so the whole result set is untrustworthy and dropping the one chunk would hide a broken store.
    for scored in chunks:
        if scored.chunk.tenant_id != ctx.tenant_id:
            # Identifiers of the caller only: the foreign tenant_id must not leak through an error.
            raise TenantIsolationError(
                "retrieval returned a chunk from another tenant",
                tenant_id=ctx.tenant_id,
                corpus_id=ctx.corpus_id,
                correlation_id=ctx.correlation_id,
            )


def assert_one_backend(
    embedder: EmbeddingPort | None,
    store: VectorStorePort | None,
    passages: PassageSearchPort | None,
) -> None:
    """Exactly one search backend: vectors (embedder AND store) or text passages, never both.

    A half-wired vector backend, or both at once, is a wiring defect; refusing here stops a run
    from silently searching the wrong index.
    """
    vector = embedder is not None and store is not None
    partial_vector = (embedder is None) != (store is None)
    if partial_vector or vector == (passages is not None):
        raise ValueError("exactly one retrieval backend must be wired")


def retrieve(
    subject: Subject,
    *,
    ctx: RequestContext,
    embedder: EmbeddingPort | None = None,
    store: VectorStorePort | None = None,
    passages: PassageSearchPort | None = None,
    top_k: int,
    min_score: float,
    logger: LoggerPort,
    corpus_policy: CorpusPolicy | None = None,
) -> list[ScoredChunk]:
    """Retrieve evidence for a subject under the tenant and ACL filter, checked before and after.

    The backend is either a vector index (`embedder` + `store`) or a text search (`passages`).
    Only step 4 differs: the ACL pre-check, the filter set, the tenant assertion, the sensitivity
    post-filter and `min_score` apply identically to both.
    """
    started = time.perf_counter()
    assert_one_backend(embedder, store, passages)

    # 1. ACL before anything else: on denial the embedder and the store are never reached.
    require_retrieval_access(ctx)

    # 2. Caller-contract checks, after the ACL so a rejection here can never be used to probe.
    if top_k < 1 or top_k > MAX_TOP_K:
        raise RetrievalBudgetError(
            "top_k outside the retrieval budget", top_k=top_k, max_top_k=MAX_TOP_K
        )
    if _UNRESOLVED_QUERY_KEY.match(subject.text.strip()):
        # Fail closed: a silent zero-recall search is worse than a refusal.
        raise FieldInvariantError("subject text is an unresolved template query key")

    # 3. The filter set, including the corpus legal-basis gate.
    filters = build_filters(ctx, subject, corpus_policy=corpus_policy)
    allowed_sensitivity = frozenset(cast("tuple[str, ...]", filters["sensitivity_in"]))

    # 4. Search with the filter inside the query, never applied afterwards.
    if passages is not None:
        candidates = passages.search_text(subject.text, ctx=ctx, top_k=top_k, filters=filters)
    else:
        assert embedder is not None and store is not None  # narrowed by assert_one_backend
        vectors = embedder.embed([subject.text], ctx=ctx)
        if not vectors or not vectors[0]:
            raise RetrievalBudgetError("query embedding is empty", **ctx.log_fields())
        candidates = store.search(vectors[0], ctx=ctx, top_k=top_k, filters=filters)

    # 5. Re-check the results. Mandatory, not an optimisation: the store is not an ACL authority.
    assert_tenant_isolation(candidates, ctx)
    kept = [
        c
        for c in candidates
        if Sensitivity.resolve(c.chunk.sensitivity).value in allowed_sensitivity
    ]
    dropped = len(candidates) - len(kept)
    if dropped:
        # Right tenant but above the ceiling: the postfilter drops and logs, per policy/postfilter.
        logger.warn(
            "retrieval.postcheck_dropped",
            reason_code="sensitivity_above_ceiling",
            dropped=dropped,
            **ctx.log_fields(),
        )

    results = sorted(
        (c for c in kept if c.effective_score >= min_score),
        key=lambda c: (-c.effective_score, str(c.chunk.chunk_id)),  # stable order on equal scores
    )

    event = "retrieval.completed" if results else "retrieval.insufficient_evidence"
    logger.info(
        event,
        top_k=top_k,
        threshold=min_score,
        candidate_count=len(candidates),
        result_count=len(results),
        dropped_postcheck=dropped,
        max_score=results[0].effective_score if results else None,
        min_score=results[-1].effective_score if results else None,
        duration_ms=round((time.perf_counter() - started) * 1000, 3),
        **ctx.log_fields(),  # identifiers only: no subject, no passage, no filename
    )
    return results

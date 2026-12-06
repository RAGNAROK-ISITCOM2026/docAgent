# 0015 - Hybrid search and model reranking deferred until a benchmark justifies them
Status: proposed
Date: 2026-12-03
Deciders: architecture owner, RAG engineer, infra-ops, QA owner
Spec sections: 00, 05, 11, 13, 14
Phase: P2

> **This decision is DEFERRED, not accepted.** Neither sparse/hybrid retrieval nor a model-based
> reranker is adopted or rejected. The gate below is what would settle it.

## Context

Section 05 lists both techniques as conditional, in the same conditional voice:

- *"Optionnel : combiner recherche dense et sparse/hybride si le benchmark le justifie."*
- *"Reranker les candidats si le nombre de résultats et la pertinence le justifient."*

Section 14 repeats it in the P2 plan — *"Reranker/hybrid search après benchmark"* — and section 11
adds the operating constraint that makes the condition real: *"Ne pas lancer localement un gros
reranker ou embedding model non mesuré."* Section 00 lists *"Recherche dense/hybride et reranking
conditionnel"* among the things the source leaves to be specified rather than settles.

The deferral is not caution for its own sake. Both techniques cost resources on a host with 8 GB and
0 GPU, and both are commonly adopted on reputation rather than measurement. A cross-encoder reranker
is a model inference per candidate: on CPU that is the single most expensive step in a retrieval
path, and it would compete with the OCR worker for the 4 vCPU the capacity policy is rationing.
Sparse retrieval means a second index — more memory, more disk, and a fusion step whose weighting is
itself a tuning problem. Neither is worth paying for before dense retrieval over a real corpus has
been measured and found wanting, and *"found wanting"* has to mean a number.

There is also an ordering argument. Chunking and the embedding profile dominate retrieval quality,
and both are still being established in
[`0014-chunking-and-embedding-profile-versioning.md`](0014-chunking-and-embedding-profile-versioning.md).
Benchmarking a reranker against an unsettled chunking strategy measures the chunker.

**What is already implemented, and is not what is deferred.**
[`../../services/worker-agent/rag/reranking.py`](../../services/worker-agent/rag/reranking.py) exists
and is in the pipeline, but it is deliberately not a model: its docstring reads *"CPU-only,
deterministic reranking of retrieved chunks — no model, no network"*, and it combines four weighted
signals — the vector score (0.45), lexical agreement with the subject's entities (0.30), document
diversity with a decay so one verbose document cannot monopolise the pack (0.15), and provenance
completeness (0.10). Its own comment names the reason: *"The VPS has 0 GPU and a 768 MB worker
budget."* So candidate ordering is already better than raw vector order, at no inference cost. What
this ADR defers is a **model-based** reranker and **sparse/hybrid** retrieval.

## Decision

Retrieval stays dense-only, with the existing deterministic CPU reranker, and neither sparse/hybrid
search nor a model-based reranker is adopted until the gate below is met.

### Gate

A superseding ADR may adopt either technique only with all of the following recorded:

1. A retrieval benchmark on a representative corpus — French, Modern Standard Arabic and bilingual
   documents, per sections 03 and 13 — using the harness at
   [`../../evaluation/harness/rag_quality/`](../../evaluation/harness/rag_quality/), with a published
   baseline for the current dense + deterministic-rerank path.
2. A **measured improvement** on context precision/recall, hit rate, MRR/NDCG and citation accuracy
   that is large enough to matter to a user, not merely statistically visible.
3. The resource cost measured **on this host**: added resident memory, added CPU per query, and P95
   latency impact, against [`../../infra/capacity/budget.md`](../../infra/capacity/budget.md) and
   [`../../infra/capacity/thresholds.md`](../../infra/capacity/thresholds.md).
4. Evidence that the added cost does not breach the 1 GB free-RAM floor or degrade API P95, and does
   not contend with OCR at concurrency 1.
5. For a hosted reranker instead of a local one: the full provider path under
   [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md) — activated provider,
   documented region and legal basis, DPA where the operator engages it, and a DPIA screening update,
   because reranking sends retrieved passages to that provider.
6. A stable chunking strategy and embedding profile, so the benchmark measures retrieval and not the
   chunker.
7. For sparse/hybrid specifically: the fusion weighting fixed and versioned, and the second index
   included in the retention and erasure tables before it holds real data.

Failing any condition, this ADR stands and dense + deterministic rerank remains the path.

## Options rejected

- **Adopting hybrid search now because it usually helps** — "usually" is the word section 05 declines
  to accept. It would add an index and a fusion parameter to tune, on a host where
  [`0005-qdrant-optional.md`](0005-qdrant-optional.md) exists because one index is already a
  budget question.
- **Running a cross-encoder reranker locally now** — forbidden in substance by section 11's rule
  against launching an unmeasured large reranker or embedding model locally. On CPU it would likely
  dominate query latency.
- **Calling a hosted reranking API now** — sends retrieved passages, which are document content, to a
  provider. That is a transfer requiring activation, legal basis and possibly a DPA, for a quality
  gain nobody has measured yet. Gate condition 5 keeps the option open with its cost visible.
- **Removing the deterministic reranker in favour of raw vector order while waiting** — would make
  the baseline worse in order to make a future comparison flattering. It costs nothing to run and it
  improves diversity and provenance completeness, so it stays.
- **Rejecting both permanently** — the source keeps both as options and the P2 plan names them. A
  permanent rejection would be a decision made without the benchmark, which is the same error in the
  opposite direction.

## Consequences

**Easier.** The retrieval path stays cheap, deterministic and explainable: scores come from a vector
search and four named weights, so a surprising ranking can be traced to a signal rather than to a
model's opinion. There is one index to operate and erase from.

**Harder.** Recall on keyword-like queries — an exact reference number, a rare proper noun, an
invoice identifier — is where dense-only retrieval is known to be weakest, and that is a plausible
shape for real document questions. The mitigation while this ADR stands is not a secret second index
but the honest one from section 05: below the relevance threshold, answer *"preuve insuffisante"*
rather than return weak passages and let a generation step dress them up.

**Must now be watched.**
- Retrieval metrics per corpus, language and document type — hit rate, MRR/NDCG, context
  precision/recall, citation accuracy, and Faithfulness
  ([`../../evaluation/harness/rag_quality/README.md`](../../evaluation/harness/rag_quality/README.md)).
- The rate of "insufficient evidence" answers. A rising rate is the signal that gate condition 1
  should be run in earnest, and it is a better trigger than intuition.
- Query latency and its P95, so the baseline for condition 3 exists before anything is added.

## Compliance impact

Deferring adds **no store, no sub-processor, no transfer and no DPIA screening change** — the
deterministic reranker runs in-process and reaches no network.

Adoption would change that, and differently for each technique. A **local model** reranker adds
memory and CPU but no recipient. A **hosted** reranker adds a recipient for document content, with
everything that follows: activated provider, documented region and retention, legal basis, DPA where
the operator engages it, tenant information, and a DPIA screening update. **Sparse/hybrid** adds a
second index of derived personal data, which must appear in the retention and erasure tables before it
holds real data and must be included in the end-to-end erasure proof — a document erased from the
dense index but surviving in a sparse one would make an erasure report false, which section 08A-G
forbids absolutely (*"jamais « effacé » sans preuve"*).

## Verification

While this ADR stands:
- [`../../services/worker-agent/rag/tests/test_reranking.py`](../../services/worker-agent/rag/tests/test_reranking.py)
  — the deterministic reranker's signals and weights.
- [`../../services/worker-agent/rag/tests/test_retrieval.py`](../../services/worker-agent/rag/tests/test_retrieval.py)
  and [`../../services/worker-agent/rag/tests/test_evidence.py`](../../services/worker-agent/rag/tests/test_evidence.py)
  — filtered dense retrieval and Evidence Pack construction.
- [`../../services/worker-agent/rag/tests/test_budget.py`](../../services/worker-agent/rag/tests/test_budget.py)
  — top-k and pack size bounds.
- [`../../evaluation/harness/rag_quality/README.md`](../../evaluation/harness/rag_quality/README.md)
  — the baseline that a future benchmark must beat.

If the gate is reached, the superseding ADR must attach the benchmark report, the before/after
metrics, the measured memory and latency cost on this host, and — for a hosted option — the provider
and transfer analysis.


## Addendum 2026-12-05 — in-document lexical retrieval ships first

Not a reversal of this ADR: no hybrid search and no reranker were added. To let agent runs answer
on one document before any index exists, `worker-agent` retrieves by **BM25 over the run's own
document blocks** (`orchestrator/adapters/lexical_retriever.py`, k1 1.2, b 0.75, scores normalised
to [0, 1], floor `AGENT_LEXICAL_MIN_SCORE` default 0.15). Blocks come from
`GET /internal/v1/runs/{id}/evidence-blocks`, read as the run's caller through the reader's ACL'd
path. It is a third backend behind `rag.retrieval.retrieve` (`PassageSearchPort`), mutually
exclusive with the dense one, and goes through the same filter, isolation and Evidence Pack gates.
The benchmark gate above still governs any hybrid or reranking step.

## Related

- [`0014-chunking-and-embedding-profile-versioning.md`](0014-chunking-and-embedding-profile-versioning.md)
  — the inputs that must stabilise first
- [`0005-qdrant-optional.md`](0005-qdrant-optional.md) — the index this would multiply
- [`0016-nli-deferred.md`](0016-nli-deferred.md) — the same gate pattern for entailment checking
- [`0011-litellm-deferred.md`](0011-litellm-deferred.md) — the same gate pattern for a dependency
- [`../../services/worker-agent/rag/README.md`](../../services/worker-agent/rag/README.md) — the RAG
  module (spec 05)

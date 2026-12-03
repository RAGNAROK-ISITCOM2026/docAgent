# 0014 - Versioned chunking strategy and embedding profile, with a reindexing procedure
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, RAG engineer, privacy officer, infra-ops
Spec sections: 00, 05, 08A-F, 08A-G, 08A-H, 09, 14
Phase: P2

## Context

Section 05 recommends a chunking approach — sections and headings first, paragraphs and tables kept
as coherent units, limited and configurable overlap, size by document profile rather than one
universal value — and then adds the requirement that makes the rest possible: *"Versionner la
stratégie afin de pouvoir réindexer."*

It pairs that with a mandatory metadata contract on every chunk: `tenant_id`, `document_id`,
`version_id`, `source_hash`; `page_number`, `block_id`, `heading_path`; `language`, `content_type`,
`chunk_id`; ACL/corpus visibility and `created_at`; `embedding_model`, `embedding_version` and
dimension; `embedding_provider`, the document's sensitivity and an expiry date.

The reason versioning is load-bearing rather than tidy: a chunk is a derived artefact whose meaning
depends on the strategy that produced it and the model that embedded it. Section 05's quality table
requires *"Modèle et dimensions fixes par collection ou migration contrôlée"* — mixing embedding
profiles in one collection produces vectors that are not comparable, so similarity scores become
meaningless in a way that looks like poor relevance rather than like an error. Without a recorded
strategy and profile on each chunk, you cannot tell which chunks are stale, which means you cannot
reindex incrementally and cannot prove a reindex is complete.

The freshness rule has a specific shape too: on a new version, reindex, and *"supprimer les anciens
chunks et vecteurs une fois le nouvel index validé"* — delete after validation, not before, so a
failed reindex does not leave the corpus unsearchable.

What is *implemented*:
[`../../services/worker-agent/rag/chunking.py`](../../services/worker-agent/rag/chunking.py) is the
strategy, identified as `CHUNKING_STRATEGY_ID = "semantic-block-v1"` with a per-document cap
(`MAX_CHUNKS_PER_DOCUMENT`), producing chunks bound to a `Provenance` from
[`../../services/shared/docagent_shared/evidence.py`](../../services/shared/docagent_shared/evidence.py);
[`../../services/worker-agent/rag/embeddings.py`](../../services/worker-agent/rag/embeddings.py)
embeds in bounded batches through an injected port with no client built locally. The strategy
identifier is a string in the artefact, which is what makes "which chunks came from which strategy"
a query rather than an archaeology exercise.

## Decision

The chunking strategy and the embedding profile are both versioned and recorded on every chunk,
together with the full section 05 metadata contract; one embedding model and dimension per collection;
a new document version or a strategy or profile change triggers a reindex whose old chunks and
vectors are deleted only after the new index is validated.

## Options rejected

- **A single universal chunk size** — section 05 refuses it (*"Taille par profil documentaire, pas
  une valeur universelle"*). A contract, an invoice and a scanned report have different structures,
  and a size that suits one fragments another mid-table.
- **Fixed-size character windows ignoring structure** — the cheapest chunker and the one that breaks
  provenance. Section 03 requires every block to be traceable to document, version, hash, page and
  `block_id`, and a window that straddles two blocks cannot cite either precisely. Citations are the
  product here, not a nicety.
- **An unversioned strategy** — makes a reindex an all-or-nothing operation over the whole corpus
  and leaves no way to tell stale chunks from current ones, so partial failures are undetectable.
- **Mixed embedding models in one collection** — produces incomparable vectors. Refused by section
  05's quality table.
- **Reindex by deleting first, then rebuilding** — a failure mid-rebuild leaves the tenant with no
  index and no old one either. Validate, then delete.
- **Keeping old vectors around "just in case" after a new version is validated** — would let
  retrieval return superseded content, which section 05 lists as the reason for the freshness rule,
  and would break the rectification obligation in section 08A-H, where the corrected-away value must
  be excluded from the RAG and from exports.
- **Storing the ACL in the chunk metadata as the authoritative copy** — the metadata carries ACL and
  corpus visibility for filtering, but authority stays in PostgreSQL
  ([`0010-postgresql-as-single-source-of-truth.md`](0010-postgresql-as-single-source-of-truth.md));
  section 09 forbids the index being the source of truth for ACL or versions.

## Consequences

**Easier.** A reindex is a scoped, resumable operation: find chunks whose strategy or profile is not
current, rebuild those, validate, delete the old. Provenance survives every transformation, so an
Evidence Pack can cite page and block and a reviewer can click through to the source. Changing the
chunker becomes a migration with a procedure instead of a corpus-wide gamble.

**Harder.** Every chunk carries a substantial metadata payload, which costs index size — a real cost
on a host where [`0005-qdrant-optional.md`](0005-qdrant-optional.md) exists precisely because memory
and disk are scarce. A profile change implies re-embedding, which means paying the embedding provider
again for the whole affected corpus, so profile changes need a cost estimate before they are
scheduled, not after. And the "validate before delete" rule means a transient period of doubled
storage.

**Must now be watched.**
- Index size and point count per tenant, against
  [`../../infra/capacity/thresholds.md`](../../infra/capacity/thresholds.md).
- Chunks whose strategy or embedding profile is not the current one — the backlog of pending
  reindexing, which should be a number someone can read.
- Retrieval quality **before and after** any strategy or profile change, so a regression is caught as
  a regression: [`../../evaluation/harness/rag_quality/README.md`](../../evaluation/harness/rag_quality/README.md).
- Provenance completeness: a citation that cannot resolve to version, hash, page and block is a hard
  error, not a warning.
- Embedding cost per reindex, alongside provider cost generally
  ([`../../scripts/cost-report.sh`](../../scripts/cost-report.sh)).

## Compliance impact

Chunks and vectors are **personal data**. Section 05 is unambiguous: *"Les vecteurs sont traités
comme des données personnelles : même ACL, conservation et effacement que le document."* They appear
in the retention table with the document's own period and in the erasure table as point deletion by
`tenant_id` and `document_id` followed by a verification search. See
[`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py),
[`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) and
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md). The chunk metadata contract includes an
expiry date for exactly this reason.

Three further obligations attach to this decision and are easy to miss:

- **Indexing is opt-in per tenant.** Only documents whose RAG the tenant enabled may be indexed —
  *"jamais tout le corpus par défaut"*.
- **Indexing sends text to an embedding provider**, so the whole of
  [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md) applies: activated provider
  only, documented region and legal basis, and local embeddings by default for Sensitive documents
  under section 08A-E. A reindex is therefore a new processing operation, not an internal maintenance
  task, and `embedding_provider` is part of the chunk metadata so the record of who saw what survives.
- **Rectification and restriction have index consequences.** A corrected value must be excluded from
  the RAG and from exports (section 08A-H), and a restricted document is frozen for LLM, RAG and
  export alike — both are point deletions, not re-ranking.

A change of embedding provider is a change of recipient and requires the DPIA screening update and
tenant information that section 08A-D attaches to any new transfer.

## Verification

- [`../../services/worker-agent/rag/tests/test_chunking.py`](../../services/worker-agent/rag/tests/test_chunking.py)
  — strategy identity, structure preservation, per-document cap and provenance binding.
- [`../../services/worker-agent/rag/tests/test_embeddings.py`](../../services/worker-agent/rag/tests/test_embeddings.py)
  — batch bounds and profile handling.
- [`../../packages/contracts/tests/test_provenance_is_mandatory.py`](../../packages/contracts/tests/test_provenance_is_mandatory.py)
  and [`../../packages/contracts/tests/test_refs_resolve.py`](../../packages/contracts/tests/test_refs_resolve.py)
  — a citation must resolve, or it is an error.
- [`../../services/worker-agent/tests/test_inter_tenant_isolation.py`](../../services/worker-agent/tests/test_inter_tenant_isolation.py)
  — metadata filters do not leak across tenants.
- [`../../scripts/erasure-e2e-test.sh`](../../scripts/erasure-e2e-test.sh) — vectors gone, with the
  control search that proves it.
- [`../../evaluation/harness/rag_quality/README.md`](../../evaluation/harness/rag_quality/README.md)
  — the before/after comparison any strategy or profile change must produce.

## Related

- [`0005-qdrant-optional.md`](0005-qdrant-optional.md) — where the vectors go, if anywhere
- [`0015-hybrid-search-and-reranking-deferred.md`](0015-hybrid-search-and-reranking-deferred.md) —
  retrieval refinements, still deferred
- [`0003-ocria-nano-1-via-liteparse-for-cpu-ocr.md`](0003-ocria-nano-1-via-liteparse-for-cpu-ocr.md)
  — Document IR is the input to chunking
- [`../../services/worker-agent/rag/README.md`](../../services/worker-agent/rag/README.md) — the RAG
  module (spec 05)
- [`../runbooks/14-move-qdrant-or-observability.md`](../runbooks/14-move-qdrant-or-observability.md)
  — index operations

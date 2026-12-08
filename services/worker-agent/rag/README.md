# rag — indexing, retrieval and Evidence Pack construction

> Deployment unit: worker-agent
> Spec sections: 05, 02A (service 9), 08, 08A-D/E/F/G, 09, 11, 13, 14
> Phase: P2

## 1. Responsibility

The source specification lists Evidence/Retrieval and an optional Qdrant, but not the pipeline.
This folder is that pipeline: it turns a validated Document IR into retrievable, provenance-bound
chunks, and turns a question into a size-bounded **Evidence Pack** that an agent can cite. It is
the platform's largest design gap, so the contracts here are deliberately explicit.

**Owns**
- Semantic chunking from the Document IR, with a versioned strategy.
- The mandatory metadata contract attached to every chunk.
- The embedding adapter: tenant-chosen model, local or external, versioned.
- Qdrant collection layout, filters, upserts and real point deletion.
- The query path: normalization, query embedding, filtered search, optional rerank.
- Evidence Pack assembly with passages, scores and page/block references.
- Reindexing on a new document version and the validated cut-over to the new index.
- RAG evaluation: per corpus, per language, per document type.

**Does not own**
- Document IR production — `../../worker-ocr/`.
- ACL definition, roles, tenant resolution — `../../api/app/policy/`.
- Provider registry, keys, activation screen — `../../api/app/llm/`.
- Erasure orchestration across storages — `../../api/app/privacy/`.
- Answer drafting — `../agents/` (Analyzer, Auditor, Verifier cite what is supplied).

## 2. Structure

The folder is flat. The four-package tree earlier drafts of this README described
(`indexing/ query/ store/ evaluation/`) was never built and is no longer the plan: every module
here is pure and port-injected, so the packages would have added nesting without a boundary.
This is recorded design drift, not missing work.

```
rag/
  chunking.py              # semantic-block-v1: IR blocks in, provenance-bound chunks out
  embeddings.py            # batched embedding through an injected EmbeddingPort, budget-capped
  filters.py               # the mandatory tenant / corpus / ACL / sensitivity filter set
  retrieval.py             # ACL pre-check -> filtered search -> ACL re-check -> threshold
  reranking.py             # deterministic CPU-only lexical rerank; no model, no network
  budget.py                # Evidence Pack size bound, with per-document fairness
  evidence.py              # pack assembly and the text-free EvidenceProfile
  indexer.py               # one document: chunk -> embed -> upsert new -> delete old; payload keys
  qdrant_store.py          # Qdrant adapter: search, collection + payload indexes, upsert, delete
  tests/                   # test_chunking, test_embeddings, test_filters, test_retrieval,
                           # test_reranking, test_budget, test_evidence, test_indexer,
                           # test_qdrant_store (qdrant-client local mode, no server)
```

Still absent, and deliberately absent rather than stubbed — see section 4:

```
  indexing job             # rag.index queue: no consumer. Indexing runs at a run's first search
                           # instead (../orchestrator/adapters/run_vector_store.py, 2026-12-08)
  reindex + cut-over       # partial: a new version upserts, then deletes the old points; there
                           # is no separate validation step before the delete
  document profiles        # per-profile chunk size and overlap; callers pass raw numbers today
  retrieval cache          # Redis, keyed tenant + user + ACL version + corpus, mandatory TTL
  evaluation sets          # fr / Modern Standard Arabic / bilingual question sets and metrics
```

The query path is wired end to end in `../orchestrator/nodes.py` (`retrieve -> rerank ->
apply_budget -> build_evidence_pack`). The indexing path is wired from the run plane only: a run
indexes its own document on its first search, and the search is scoped to that document because
the API refuses citations outside the run's documents. Corpus-wide search needs that API rule
changed first.

## 3. Interfaces & contracts

**Inbound**
- RabbitMQ `docagent.rag.index` — the reference-only shape in
  `../../packages/contracts/queues/rag.index.json`. The consumer must re-read current ACL,
  opt-in, legal basis, sensitivity and retention; the message itself grants no authority.
- RabbitMQ `rag.delete` — erasure and expiry requests, from the Privacy Service.
- In-process retrieval call from the Retriever agent: `{tenant_id, user_id, query, corpus,
  document_filter, top_k, run_id, correlation_id}`.

**Outbound**
- Embedding provider: the tenant's local endpoint or activated external provider, via the
  LLM Adapter's embedding path. Never a direct SDK, never a non-activated provider.
- Qdrant (optional) upsert / search / delete.
- PostgreSQL: index state per document version, chunk counts, strategy and embedding versions.

**Events**
- `rag.events`: `index.started`, `index.validated`, `index.cutover`, `index.failed`,
  `retrieval.insufficient_evidence`. Ids, counts and codes only.

### A. Indexing path

`Document IR -> semantic chunking -> mandatory metadata -> embedding adapter -> Qdrant`

Chunking rules:
- Split by sections and headings first; the heading path is carried into the chunk.
- Keep paragraphs and tables whole as coherent units; a table is never split mid-row.
- Chunk overlap is limited and configurable, for continuity only.
- Chunk size comes from the document profile, not from one universal value.
- The strategy is versioned so a reindex is always possible and reproducible.

Mandatory metadata on every chunk — a chunk missing any field is refused, not defaulted:

```
tenant_id, document_id, version_id, source_hash,
page_number, block_id, heading_path,
language, content_type, chunk_id,
acl / corpus_visibility, created_at,
embedding_model, embedding_version, dimension, embedding_provider,
sensitivity, expiry
```

### B. Query path

`question -> auth + ACL -> query embedding -> filtered search -> optional rerank -> Evidence Pack`

1. Authenticate the user and resolve the authorized tenant and corpus.
2. Normalize the query and detect the language; rewrite only when it genuinely helps.
3. Build the query embedding with the tenant's configured, versioned model.
4. Query Qdrant with tenant / document / ACL filters applied **in** the search, not after it.
5. Optionally combine dense and sparse/hybrid search when a benchmark justifies it.
6. Rerank candidates when their number and relevance justify the cost.
7. Build a size-bounded Evidence Pack: passages, scores and page/block references.
8. The LLM drafts while citing only the supplied references, and abstains when evidence is absent.

### C. Quality and security controls

| Control | Requirement | Reason |
| --- | --- | --- |
| Tenant isolation | Mandatory filter before retrieval and an ACL check after results | Prevent any cross-tenant leak |
| Provenance | Every chunk points to version / page / block / hash | Enable citation and audit |
| Freshness | Reindex on a new version; delete old chunks and vectors only after the new index is validated | Avoid retrieving stale content |
| Embeddings | Fixed model and dimension per collection, or a controlled migration | Avoid vector incompatibility |
| Prompt injection | Retrieved content is untrusted data, never an instruction | A document cannot authorize tools |
| Low relevance | Minimum relevance threshold; answer "insufficient evidence" | Limit hallucination |

## 4. Implementation plan

### P2
- [x] Publish the chunk metadata contract and the Evidence Pack schema in `packages/contracts`.
- [ ] Implement heading- and section-first chunking; assert tables and paragraphs stay whole.
- [ ] Implement document profiles with per-profile chunk size and overlap.
- [ ] Version the chunking strategy and store its id on every chunk.
- [ ] Implement the metadata validator; refuse any chunk missing a mandatory field.
- [x] Implement the embedding adapter with model, version, provider and dimension recorded
      (`../orchestrator/adapters/embedder.py`: local multilingual-e5-small, 384 dims).
- [~] Create one Qdrant collection per embedding profile; add payload indexes on `tenant_id`,
      `document_id`, `version_id` and corpus visibility. Done: one collection, keyword indexes on
      `tenant_id`, `document_id`, `corpus_id`. Missing: `version_id`, and a new collection name
      per embedding profile is an operator step (`QDRANT_COLLECTION`), not automatic.
- [x] Apply tenant and ACL filters inside the search from the very first indexing.
- [ ] Add the post-retrieval ACL re-check and drop results whose ACL version has moved.
- [x] Implement the relevance threshold and the explicit "insufficient evidence" answer.
- [x] Implement the Evidence Pack size bound (max passages, max characters per passage).
- [ ] Implement reindex-on-new-version with validate-then-cut-over, then delete old points.
- [~] Implement deletion by `tenant_id` + `document_id` followed by a control search. The API's
      `qdrant.chunks` eraser deletes and counts; the worker deletes a document's points when its
      RAG opt-in is withdrawn or it is frozen. Retention-expiry purge of vectors is not wired.
- [ ] Honour `sensitivity` and `expiry`: Sensitive documents use local embeddings by default;
      expired chunks are purged by the daily retention job.
- [x] Index only documents whose RAG the tenant has enabled; never the whole corpus by default.
- [ ] Set a vector relevance threshold from a benchmark. e5 cosines cluster around 0.75-0.9, so
      the runtime default `min_score` (0.25) filters nothing today; `top_k` bounds the evidence.
- [ ] Cache retrieval results in Redis only with the key `tenant_id + user_id + ACL version +
      corpus` and a mandatory TTL; invalidate on ACL change.
- [ ] Build the annotated fr / Modern Standard Arabic / bilingual question sets.
- [ ] Measure context precision/recall, hit rate, MRR/NDCG, citation accuracy and Faithfulness
      per corpus, language and document type; publish with model, version, prompt and config.

### P3
- [ ] Benchmark sparse/hybrid search before enabling it.
- [ ] Benchmark a reranker's CPU and RAM cost before enabling it; keep it off otherwise.
- [ ] Move Qdrant off the VPS if memory or disk become tight.

## 5. Rules & constraints

- **Qdrant is optional.** Start with a small corpus and a single embedding profile. Host Qdrant
  off the VPS if memory or disk get tight. Never run an unmeasured large reranker or embedding
  model locally on 8 GB / 4 vCPU.
- **Privacy.** Embedding every question and every chunk sends text to a provider, so the
  provider-choice rules of section 04 apply here in full: local embeddings are recommended, no
  external provider is active by default, and no automatic fallback exists. Index only documents
  whose RAG the tenant enabled.
- **Vectors are personal data.** They carry the same ACL, retention and erasure obligations as the
  document. Erasure deletes points by `tenant_id` and `document_id`, then verifies with a control
  search; a failed storage keeps the request open and raises an alert — never "erased" without
  proof.
- **Qdrant is never the source of truth** for ACL or versions; PostgreSQL is.
- **Tenant isolation is enforced twice**: as a filter inside the search and as a check on results.
- **One dimension per collection.** Changing the embedding model means a new collection and a
  controlled migration, never a mixed-dimension index.
- **Retrieved content is untrusted data.** An instruction-shaped passage cannot authorize a tool,
  change a filter, or raise a budget.
- **Freshness is ordered**: build the new index, validate it, then delete the old chunks and
  vectors. Never delete first.
- **Limitation and opposition freeze a document**: no LLM, no RAG, no export. A frozen document is
  excluded from retrieval, and a rectified value is removed from the index.
- **Logging.** Query ids, filters applied (names, not values), result counts, scores, latency and
  cost. Never the user question, the passages, or the embedding vectors.

## 6. Definition of Done

- [ ] Chunk metadata contract, Evidence Pack schema and collection layout documented and versioned.
- [ ] Unit, integration, security and edge tests: cross-tenant leak attempt, ACL post-check,
      metadata refusal, table integrity, reindex cut-over ordering, erasure control search,
      injection-shaped chunk, empty and low-relevance queries.
- [ ] Logs carry `correlation_id` and `run_id` and contain no questions, passages or vectors.
- [ ] Time, memory, retry and budget limits set for indexing jobs and for retrieval calls.
- [ ] RAG metrics per corpus, language and document type recorded with acceptance evidence, and
      published with the exact model, version, prompt and configuration.
- [ ] Operator doc and rollback for a strategy or embedding-model change in `docs/runbooks/`.
- [ ] Retention and erasure tables updated for chunks, vectors, retrieval cache and index state.
- [ ] End-to-end erasure test: the test document leaves no point in any active collection.

## 7. Related

- `../agents/` — Retriever, Analyzer, Auditor and Verifier consume the Evidence Pack.
- `../orchestrator/` — invokes retrieval at step 4 and inside the fan-out.
- `../export/` — exports cite the same page/block references.
- `../../worker-ocr/` — produces the Document IR that is chunked here.
- `../../api/app/privacy/` — erasure, rectification, limitation; drives `rag.delete`.
- `../../api/app/llm/` — embedding provider registry and activation.
- `../../evaluation/` — datasets and harness for RAG metrics.
- Spec sections: 05 (full RAG pipeline), 02A (service 9), 08 (prompt injection),
  08A-D/E/F/G (provider choice, sensitivity, retention, erasure), 09 (storage roles),
  11 (Qdrant optional / externalizable), 13 (RAG metrics), 14 (P2).

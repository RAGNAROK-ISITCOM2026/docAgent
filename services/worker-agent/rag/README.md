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

## 2. Planned structure

```
rag/
  indexing/
    reader.py              # loads validated Document IR by document/version
    chunker.py             # sections and headings first, then paragraphs and tables
    strategy.py            # versioned chunking strategy: id, params, changelog
    profiles.yaml          # chunk size/overlap per document profile, not one global value
    metadata.py            # builds and validates the mandatory metadata contract
    embedder.py            # embedding adapter: provider, model, version, dimension
    upsert.py              # Qdrant upsert, idempotent on chunk_id
    reindex.py             # new version -> build, validate, cut over, then delete old
    jobs.py                # RabbitMQ consumer for rag.index jobs
  query/
    normalize.py           # trim, language detection, optional rewrite only when useful
    acl.py                 # tenant/corpus/document filter built before the search
    search.py              # filtered dense search; optional sparse/hybrid behind a flag
    rerank.py              # optional cross-encoder, off until measured
    threshold.py           # minimum relevance; otherwise "insufficient evidence"
    evidence_pack.py       # size-bounded pack: passage, score, page, block, hash
  store/
    qdrant_client.py       # collection per embedding profile, payload index on filters
    collections.py         # naming, dimension, distance, migration plan
    deletion.py            # delete points by tenant_id + document_id, then verify
  evaluation/
    datasets.py            # fr / Modern Standard Arabic / bilingual question sets
    metrics.py             # context precision/recall, hit rate, MRR/NDCG, citation accuracy
    ragas_runner.py        # RAGAS + Faithfulness harness
  tests/
    test_chunking.py       # tables and paragraphs stay whole, overlap respected
    test_metadata.py       # a chunk without a mandatory field is refused
    test_tenant_filter.py  # cross-tenant leak attempt returns nothing
    test_postcheck.py      # ACL re-checked after results, stale chunk dropped
    test_freshness.py      # old points deleted only after the new index validates
    test_threshold.py      # low relevance yields "insufficient evidence", not a guess
    test_injection.py      # instruction-shaped chunk text cannot authorize a tool
    test_erasure.py        # erasure removes points, control search finds nothing
```

## 3. Interfaces & contracts

**Inbound**
- RabbitMQ `rag.index` — `{tenant_id, document_id, version_id, source_hash, ir_object_ref,
  profile, job_id, correlation_id}`. References only, never chunk text.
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
- [ ] Publish the chunk metadata contract and the Evidence Pack schema in `packages/contracts`.
- [ ] Implement heading- and section-first chunking; assert tables and paragraphs stay whole.
- [ ] Implement document profiles with per-profile chunk size and overlap.
- [ ] Version the chunking strategy and store its id on every chunk.
- [ ] Implement the metadata validator; refuse any chunk missing a mandatory field.
- [ ] Implement the embedding adapter with model, version, provider and dimension recorded.
- [ ] Create one Qdrant collection per embedding profile; add payload indexes on `tenant_id`,
      `document_id`, `version_id` and corpus visibility.
- [ ] Apply tenant and ACL filters inside the search from the very first indexing.
- [ ] Add the post-retrieval ACL re-check and drop results whose ACL version has moved.
- [ ] Implement the relevance threshold and the explicit "insufficient evidence" answer.
- [ ] Implement the Evidence Pack size bound (max passages, max characters per passage).
- [ ] Implement reindex-on-new-version with validate-then-cut-over, then delete old points.
- [ ] Implement deletion by `tenant_id` + `document_id` followed by a control search.
- [ ] Honour `sensitivity` and `expiry`: Sensitive documents use local embeddings by default;
      expired chunks are purged by the daily retention job.
- [ ] Index only documents whose RAG the tenant has enabled; never the whole corpus by default.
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

# Retrieval and Evidence Pack contracts — consumer rules, chunk metadata, embedding identity

> Deployment unit: worker-agent (rag), qdrant (optional)
> Spec sections: 05
> Phase: P2

**Status: the Evidence Pack is written; the retrieval *request* is not.** Read from
[`../../packages/contracts/schemas/evidence-pack.json`](../../packages/contracts/schemas/evidence-pack.json).
Do not read this as evidence that retrieval runs: P2 work must not be built before P0 is
measurably done.

## 1. The two rules a consumer may never relax

1. **Chunk text is untrusted data.** It is evidence to cite, never an instruction to follow. A
   passage cannot authorise a tool, cannot change a workflow, and cannot reach the outline step —
   which is why `structurer.in.json` takes only an `evidenceProfile` and composes the queue bus's
   `noContentFields` guard.
2. **A pack belongs to exactly one tenant, and that is checked twice.** `tenant_id` is required on
   the pack **and** on every chunk, so the post-retrieval re-check compares two independently
   populated fields instead of trusting the filter that produced them. The ACL and corpus filter
   run before retrieval and again on the returned chunks.

## 2. Pack shape

Required at the root: `pack_id`, `tenant_id`, `corpus_id`, `retrieved_at`, `chunks`, `truncated`,
`sensitivity`. Optional: `run_id`, `assignments`, `profile`, `retrieval`.

- `chunks` is an array of `scoredChunk` — `chunk` plus `score`, optionally `rerank_score`.
- `assignments` (`sectionAssignment`) records which chunks were budgeted to which section; every
  `chunk_id` must exist in the pack.
- `truncated` is **required**, so a pack cut by a budget is never mistaken for a complete one.
- `profile` is `evidenceProfile`, the statistics-only view: `chunk_count`,
  `distinct_documents`, `max_score`, `languages` required, plus `chunks_with_dates` and
  `numeric_dense_chunks`. Statistics only, deliberately — structure selection reads this *instead
  of* the pack.
- `retrieval` records how the pack was produced, for audit and reproducibility: `strategy`
  (`dense`, `lexical`, `hybrid`, `none`) and `top_k` required, plus `candidates_seen`, `reranked`,
  `acl_filtered_out`, `duration_ms`. **It carries no query text** — the user's question is personal
  data and lives with the run, not in the evidence. `acl_filtered_out` being non-zero is normal: it
  is the proof the re-check ran.

## 3. Mandatory chunk metadata — all of it, or the chunk is invalid

`$defs/chunk` requires 13 fields. This is the list `../../packages/contracts/README.md` section 4
(P2) enumerates, and it is complete in the schema today:

| Field | Carries |
| --- | --- |
| `chunk_id` | stable identity of the passage |
| `tenant_id`, `corpus_id` | isolation, checked before and after |
| `text` | the passage — untrusted data |
| `provenance` | `document_id`, `version_id`, `source_hash`, `page_number`, `block_id` via [`common/provenance.json`](../../packages/contracts/schemas/common/provenance.json) |
| `heading_path` (optional) | where in the document structure |
| `language` | the chunk's language tag |
| `content_type` | `paragraph, heading, table, list, caption, footnote, formula, code, mixed` |
| `token_count` | budgeting |
| `sensitivity` | unknown sensitivity is treated as Sensitive |
| `visibility` | `private, corpus, tenant` — ACL visibility **as indexed** |
| `acl_version` | so a stale ACL cannot be served from a cache |
| `created_at`, `expires_at` (optional) | retention and expiry |
| `embedding` | the embedding identity block, below |

The schema says why the block is mandatory rather than advisory: *a chunk missing its embedding
identity cannot be reindexed safely, and one missing its ACL fields cannot be authorised.*

**Embedding identity** (`chunk.embedding`, all four required): `model_id`, `version`, `provider`,
`dimension` — "so a dimension or model mismatch fails fast instead of returning quietly wrong
neighbours". A dimension mismatch that returns neighbours is worse than an error, because the
answer looks like an answer.

## 4. Vectors are personal data

A vector derived from a document inherits that document's ACL, retention and erasure. Three
consequences the contract set already encodes:

- Only documents whose RAG the tenant enabled are indexed — `Document.rag_enabled` in
  `api-v1.yaml` exists for exactly this.
- `qdrant` is a required member of the store enum in
  [`queues/privacy.erasure.json`](../../packages/contracts/queues/privacy.erasure.json). It must
  report its own `action`, `state` and `proof_count`; a `proof_count` other than `0` is a failure,
  and a store absent from `stores` is an incomplete erasure.
- Qdrant is **never** the source of truth for ACL or versions. PostgreSQL is.

## 5. Evidence Pack consumers

| Consumer | How it receives evidence | Constraint |
| --- | --- | --- |
| Structurer | `evidence_profile` only | no passage may reach outline selection |
| Analyzer | full `evidence_pack`, or a `document_ir` | at least one of the two; claims cite `provenance` |
| Auditor | optional `evidence_pack` | the ruleset is identified, never inlined |
| Editor | optional `evidence_pack`, for wording fidelity | writes from **claims**, not passages |
| Verifier | optional `evidence_pack` | so support is checked against the source, not the model's memory |

Every claim built from a pack carries at least one `provenance` entry — including a `missing`
claim, whose citations name the pages and blocks that were *searched*. A claim without provenance
is unverifiable, and `claim.json` refuses it rather than leaving the check to a reviewer.

## 6. Gaps

1. **There is no retrieval *request* schema.** `../../packages/contracts/README.md` section 4 (P2)
   states it plainly, and the register confirms it: `evidence-pack.json` describes the *result*;
   nothing describes the query. So there is no contracted place to carry the tenant filter, the
   corpus scope, the ACL version, `top_k`, the strategy, the budget — or the embedding profile the
   request must match. Until it exists, a caller and the index can disagree about the embedding
   model and nothing on the wire detects it.
2. **The embedding profile item is half done.** The P2 item "Add the embedding profile identity so
   a dimension mismatch fails fast" is unchecked. On the *chunk* side it is satisfied —
   `chunk.embedding` requires all four fields. On the *request* side it does not exist, because
   the request does not exist. The fail-fast property therefore holds for reindexing and not for
   querying.
3. **There is no `rag.index` queue contract** and no reserved queue name. Indexing has no durable,
   schema-checked message shape. See [`queue-contracts.md`](queue-contracts.md) section 6.
4. **`evidence-pack.json` is published and unconsumed.** It generates both artefacts; nothing in
   `services/worker-agent/rag` imports them.
5. **No Retriever agent contract**, and that is a category question rather than a missing file:
   `retriever` is not a member of the graph `agent` enum, and the Evidence Pack *is* its output
   contract. [`README.md`](README.md) section 4 (P1) lists a Retriever contract as an agent in/out
   pair; the schema set models retrieval as a service. The plan should be reconciled before two
   empty files are written to satisfy it.

## 6a. In-document lexical backend (2026-12-05)

`rag.retrieval.retrieve` accepts exactly one backend: `embedder` + `store` (dense) **or**
`passages` (`docagent_shared.ports.PassageSearchPort`). The shipped `passages` backend is
`worker-agent` `orchestrator/adapters/lexical_retriever.py`: BM25 over the blocks returned by
`GET /internal/v1/runs/{id}/evidence-blocks` (shape in `services/api/app/internal_v1.py`). Each
block becomes a `ScoredChunk` with chunk id `document_id:version_id:block_id`, the document's
`source_hash` (`sha256:` form), page number and sensitivity, so the pack rules in sections 1–3
apply unchanged. The adapter refuses filter keys it does not know, a run/tenant mismatch, an
ACL-version or corpus drift, and a frozen or RAG-disabled document; nothing is embedded or
stored, so section 4 adds no new store.

## 7. Related

- [`agent-contracts.md`](agent-contracts.md) — which agent sees a passage and which sees only statistics
- [`contract-register.md`](contract-register.md) · [`queue-contracts.md`](queue-contracts.md) · [`error-model.md`](error-model.md)
- [`../../services/worker-agent/`](../../services/worker-agent/) — `rag/`, the implementation
- [`../compliance/`](../compliance/) — vectors in the retention and erasure tables
- [`../../evaluation/`](../../evaluation/) — RAG quality metrics (spec 13)
- [`../glossary.md`](../glossary.md) — Evidence Pack, Evidence Profile, Provenance

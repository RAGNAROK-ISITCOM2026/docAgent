---
name: rag-pipeline
description: Retrieval rules — chunking, mandatory metadata, filtered search, Evidence Packs, reindexing, thresholds, vectors as personal data. Use when touching services/worker-agent/rag.
---

# RAG pipeline

Read `services/worker-agent/rag/README.md`. This is the least-specified part of the source design,
so these rules carry more weight than usual.

## Indexing
Document IR → semantic chunking → metadata → embedding → Qdrant.
Chunk by sections and headings first. Keep paragraphs and tables whole. Overlap limited and
configurable. Size per document profile, never one universal value. Version the strategy so a
reindex is possible.

## Mandatory metadata on every chunk
`tenant_id` · `document_id` · `version_id` · `source_hash` · `page_number` · `block_id` ·
`heading_path` · `language` · `content_type` · `chunk_id` · ACL/corpus visibility · `created_at` ·
`embedding_model` · `embedding_version` · `dimension` · `embedding_provider` · sensitivity · expiry.
A chunk missing any of these is not indexable.

## Query path
Question → auth and ACL → query embedding → filtered search → optional rerank → Evidence Pack.
The filter goes inside the search, not after it. Results are re-checked against the ACL.

## Evidence Pack
Bounded size. Passages with scores and page/block references. The model cites only what the pack
contains, and abstains when the evidence is missing.

## Thresholds and freshness
Below the relevance threshold the answer is "insufficient evidence". On a new document version,
reindex and delete the old chunks and vectors only after the new index is validated.

## Embeddings
One embedding model and dimension per collection, or a controlled migration. Embedding sends text
to a provider, so the provider-choice rules apply here too — local embeddings are the default for
sensitive data.

## Privacy
Index only documents whose RAG the tenant enabled; never the whole corpus by default. Vectors are
personal data: same ACL, retention, and erasure as their document, with a verification search
after deletion.

## VPS
Qdrant is optional. Start with a small corpus and one embedding profile. Host Qdrant off-VPS when
memory or disk tighten. Never run an unmeasured reranker or embedding model locally.

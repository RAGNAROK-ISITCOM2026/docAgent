import type { EvidencePack } from "@docagent/contracts/schemas/evidence-pack";

export const SYNTHETIC_EVIDENCE: EvidencePack["chunks"][number] = {
  chunk: {
    chunk_id: "demo-chunk-01",
    tenant_id: "demo-tenant",
    corpus_id: "demo-corpus",
    text: "Synthetic example only: this fictional procedure has a review period of 30 days.",
    provenance: {
      document_id: "demo-document",
      version_id: "demo-version",
      source_hash: `sha256:${"0".repeat(64)}`,
      page_number: 1,
      block_id: "demo-block-01",
    },
    heading_path: ["Fictional procedure"],
    language: "en",
    content_type: "paragraph",
    token_count: 13,
    sensitivity: "public",
    visibility: "corpus",
    acl_version: "demo-acl-v1",
    created_at: "2026-12-05T00:00:00Z",
    expires_at: null,
    embedding: {
      model_id: "synthetic-only",
      version: "0",
      provider: "synthetic",
      dimension: 1,
    },
  },
  score: 0.92,
};

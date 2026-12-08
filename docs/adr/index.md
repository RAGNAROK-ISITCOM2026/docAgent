# ADR index

Every decision record in this folder, newest number last. Numbers are allocated in merge order,
never reused and never renumbered. An accepted ADR is not edited in place: a changed mind produces a
new ADR, and both files link to each other.

This index is the entry point used by [`../architecture/`](../architecture/) and by onboarding. It
is maintained in the same change as the ADR it lists — an ADR that is not listed here does not
satisfy the Definition of Done in [`README.md`](README.md).

Status values follow the lifecycle in [`README.md`](README.md): `proposed` → `accepted` | `rejected`;
an `accepted` ADR may later become `superseded`. **Deferred** decisions are recorded as `proposed`:
the question is open, the record states what is deferred, and a `### Gate` section names the
measurement, contract or control that would settle it. "Not decided yet" is a record, not a gap.

## P0 — foundations and privacy

| # | Decision | Status | Date | Spec | Superseded by |
|---|---|---|---|---|---|
| [0001](0001-tinyauth-over-keycloak.md) | Tinyauth over Keycloak | accepted | 2026-12-03 | 08, 11 | — |
| [0002](0002-versitygw-over-minio-aistor.md) | VersityGW over MinIO/AIStor | accepted | 2026-12-03 | 09, 11 | — |
| [0003](0003-ocria-nano-1-via-liteparse-for-cpu-ocr.md) | OCRia-nano-1 via LiteParse for CPU OCR, native PDF text first | **superseded by [0021](0021-tesseract-supersedes-ocria-nano-1.md)** | 2026-12-03 | 03, 11 | — |
| [0004](0004-no-generative-llm-weights-on-the-vps.md) | No generative LLM weights on the VPS by default | accepted | 2026-12-03 | 04, 11 | — |
| [0005](0005-qdrant-optional.md) | Qdrant stays optional and separately activatable | accepted | 2026-12-03 | 05, 09, 11 | — |
| [0006](0006-redis-is-cache-only.md) | Redis is cache-only, mandatory TTL, ACL-scoped key | accepted | 2026-12-03 | 09 | — |
| [0007](0007-three-llm-provider-modes.md) | Three LLM provider modes, platform key off by default | accepted | 2026-12-03 | 04, 08A-D | — |
| [0008](0008-six-to-eight-deployment-units.md) | Six to eight deployment units for fourteen logical services | accepted | 2026-12-03 | 02A, 11 | — |
| [0009](0009-english-documentation-language.md) | English documentation language, French proper nouns preserved | accepted | 2026-12-03 | 00, 14 | — |
| [0010](0010-postgresql-as-single-source-of-truth.md) | PostgreSQL as single source of truth; RabbitMQ carries references only | accepted | 2026-12-03 | 09, 08A-G | — |

## P1 — LLM and agents

| # | Decision | Status | Date | Spec | Superseded by |
|---|---|---|---|---|---|
| [0011](0011-litellm-deferred.md) | LiteLLM deferred; the internal LLM Adapter stays | **proposed — deferred** | 2026-12-03 | 02A, 04 | — |
| [0012](0012-deterministic-decision-maker.md) | Deterministic Decision Maker, LLM planning call optional | accepted | 2026-12-03 | 06, 08 | — |
| [0013](0013-mandatory-human-review.md) | Human review mandatory whenever a result can affect a person | accepted | 2026-12-03 | 06, 08A-H | — |
| [0022](0022-weasyprint-for-designed-pdf-exports.md) | WeasyPrint renders designed PDF exports (classique, moderne, rapport); pypdf builds the `original` theme | accepted | 2026-12-08 | 06, 07, 11, 12 | — |
| [0023](0023-conversational-assistant.md) | A conversational assistant answers through the worker, unreviewed, and only proposes actions | accepted | 2026-12-08 | 04, 06, 07, 08, 09, 11 | — |

## P2 — RAG

| # | Decision | Status | Date | Spec | Superseded by |
|---|---|---|---|---|---|
| [0014](0014-chunking-and-embedding-profile-versioning.md) | Versioned chunking strategy and embedding profile, with reindexing | accepted | 2026-12-03 | 05 | — |
| [0015](0015-hybrid-search-and-reranking-deferred.md) | Hybrid search and model reranking deferred until a benchmark justifies them | **proposed — deferred** | 2026-12-03 | 05, 13 | — |

## P3 — advanced

| # | Decision | Status | Date | Spec | Superseded by |
|---|---|---|---|---|---|
| [0016](0016-nli-deferred.md) | NLI deferred until a multilingual benchmark and a memory profile exist | **proposed — deferred** | 2026-12-03 | 06, 13 | — |
| [0017](0017-github-docs-subgraph-disabled-by-default.md) | GitHub documentation subgraph disabled by default, read-only, isolated | accepted | 2026-12-03 | 02A, 06 | — |
| [0018](0018-externalise-observability-stack-deferred.md) | Externalising the Grafana/Loki stack deferred behind a measurement and a transfer gate | **proposed — deferred** | 2026-12-03 | 10, 11 | — |
| [0019](0019-opaque-prefixed-resource-ids.md) | Job, run and rights-request ids are opaque prefixed strings, not UUIDs | accepted | 2026-12-03 | 03, 09, 12 | — |
| [0020](0020-ocria-nano-1-artefact-provenance.md) | OCRia-nano-1 artefact pinned to one verified revision, Research Purposes use only | superseded by [0021](0021-tesseract-supersedes-ocria-nano-1.md) | 2026-12-04 | 03, 11, 14 | — |
| [0021](0021-tesseract-supersedes-ocria-nano-1.md) | Tesseract + pdftoppm supersede OCRia-nano-1 + LiteParse; the recogniser is a package, not a staged artefact | accepted | 2026-12-04 | 03, 11 | supersedes [0003](0003-ocria-nano-1-via-liteparse-for-cpu-ocr.md), [0020](0020-ocria-nano-1-artefact-provenance.md) |

## Deferred decisions and their gates

Four decisions are open. Each is a `proposed` ADR whose `### Gate` names what would settle it.

| # | What is deferred | The gate, in one line |
|---|---|---|
| [0011](0011-litellm-deferred.md) | Adopting LiteLLM in front of the LLM Adapter | A named governance requirement the internal adapter cannot meet, plus proof that no fallback crosses a provider or mode boundary and that no prompt or response is ever recorded |
| [0015](0015-hybrid-search-and-reranking-deferred.md) | Sparse/hybrid retrieval and a model-based reranker | A retrieval benchmark on French, Arabic and bilingual corpora showing a user-visible gain, with the memory, CPU and P95 cost measured on this host |
| [0016](0016-nli-deferred.md) | An NLI entailment model for the Auditor and Verifier | A multilingual benchmark with per-language contradiction-class precision and recall, plus a memory and CPU profile on this host |
| [0018](0018-externalise-observability-stack-deferred.md) | Moving the Grafana/Loki backend off the VPS | A breached capacity threshold, and then a signed DPA, validated region, encryption, restricted access, proven erasure and a log-leak test passing against the external pipeline |

Three further decisions are **accepted** but gate an *activation* rather than the decision itself —
enabling the component is a new ADR under section 5 of [`README.md`](README.md):
[0005](0005-qdrant-optional.md) (Qdrant), [0017](0017-github-docs-subgraph-disabled-by-default.md)
(GitHub subgraph) and the mode C branch of [0007](0007-three-llm-provider-modes.md) (platform key).

## Open obligations carried by accepted ADRs

These are recorded so they are not mistaken for settled. Each is named in the ADR's Verification
section as something not yet verifiable.

| From | Obligation |
|---|---|
| [0001](0001-tinyauth-over-keycloak.md) | MFA support for `platform_admin` and `tenant_admin` in the retained Tinyauth version is **unverified**, while section 08 makes MFA mandatory |
| [0021](0021-tesseract-supersedes-ocria-nano-1.md) | Supersedes 0003. The licence obligation is **discharged** — Tesseract is Apache-2.0 and poppler-utils GPL-2.0-or-later, both driven as separate CLI processes. The measurement obligation is **inherited and enlarged**: character error, word error, page confidence and needs-review rate are all still `non mesurée`, and Tesseract's Arabic accuracy on scanned diacritic-bearing documents is weaker than its Latin-script accuracy and unmeasured here |
| [0002](0002-versitygw-over-minio-aistor.md) | The object volume is a single point of failure until a restore has actually been performed and dated |
| [0020](0020-ocria-nano-1-artefact-provenance.md) | The model is licensed for Research Purposes only; serving real tenants needs a commercial licence or a replacement engine |
| [0022](0022-weasyprint-for-designed-pdf-exports.md) | `worker-export` memory (320m) and render time are workstation figures, not VPS measurements; the image build with the new font and Pango packages has not been run; the `original` theme notes cited pages rather than highlighting cited blocks |
| [0023](0023-conversational-assistant.md) | No real Anthropic call has been made through this path; chat/run interleaving latency and memory are unmeasured; a document-less chat is resolved at `confidential` by judgement, with no content classifier; no tenant-level daily LLM budget is enforced on chat |

## Contradictions in the source, recorded not resolved

The French source is read-only and is never edited to match a later decision. Where it contradicts
itself, the ADR that has to act on it records the discrepancy and says which reading this repository
follows.

| Where | The discrepancy | Recorded in |
|---|---|---|
| Sections 01, 02, 12 vs 02A | Progress streaming is described as SSE in three places and as a bidirectional WebSocket Realtime Gateway in another; the approve/reject/cancel commands section 02A requires need a bidirectional channel | [0008](0008-six-to-eight-deployment-units.md) — resolved in favour of WebSocket/AG-UI |
| Section 02A vs sections 10 and 14 | The deployment-unit table makes an external Grafana/Loki stack the launch default, while the roadmap makes externalisation a conditional P3 step — and section 10 gates it on a DPA, region, encryption, access and proven erasure, which cannot be a launch default | [0018](0018-externalise-observability-stack-deferred.md) — resolved in favour of light local collection, with the ambiguity itself made part of the gate |

Two smaller inconsistencies are noted here and have not yet forced a decision: section 02A lists
*fallback* among the LLM Provider Gateway's responsibilities while section 04 forbids automatic
fallback and permits only an explicit, authorised one — the two are reconcilable but the catalogue
entry reads more permissively than the rule; and the agent roster differs between section 00
(*"Analyzer, Evidence/Retrieval, Editor, Auditor, Verifier, Structurer, Evaluator et Human
Reviewer"*) and section 02A (the same list with Human Reviewer replaced by an Export Planner and
Evidence/Retrieval renamed Retriever), which [`../glossary.md`](../glossary.md) already standardises.

## Related

- [`README.md`](README.md) — the rules, the lifecycle and the template
- [`template.md`](template.md) — copy this to start a new ADR
- [`../architecture/README.md`](../architecture/README.md) — the architecture these decisions shape
- [`../contracts/README.md`](../contracts/README.md) — contract consequences of a decision
- [`../compliance/README.md`](../compliance/README.md) — legal consequences of a provider or storage
  decision
- [`../runbooks/README.md`](../runbooks/README.md) — activation and deactivation procedures
- [`../spec-index.md`](../spec-index.md) — spec sections `00..14` and where each is expanded
- [`../glossary.md`](../glossary.md) — the preserved proper nouns

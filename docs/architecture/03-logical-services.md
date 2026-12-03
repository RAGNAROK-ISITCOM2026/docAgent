# 03 — The 14 logical services

> Spec sections: 02, 02A
> Status: **mixed — see the Build column. Nothing is deployed.**
> Phase: P0

A logical service is a responsibility boundary with its own contract and permissions. It is not a
container. The mapping onto the units that actually run is [`04-deployment-units.md`](04-deployment-units.md).

Build column: `built` = source exists and is covered by the Python/TS suites · `config only` =
configuration exists, no runtime proof · `partial` = part of the specified surface exists ·
`absent` = specified, not written. **No entry is `deployed`.**

| # | Logical service | Responsibility | Interfaces | Build |
|---|---|---|---|---|
| 1 | Web / BFF | UX, session, server-side composition. Never runs OCR, RAG batch, or a long generation. | HTTP to the API; AG-UI stream to the browser | built (`apps/web`) |
| 2 | Identity Edge | Sole ingress. Terminates TLS, authenticates via Tinyauth, strips client-injected `Remote-*`, sets the trusted identity headers, rate-limits. | HTTP in; forwards to `web` / `api` | config only (`apps/edge-auth`) |
| 3 | API & Policy | Request contract, ACL and tenant filter **before and after** every read / retrieval / export / approval, job creation, idempotency, error envelope. | REST `/api/v1`; publishes to RabbitMQ | built (`services/api/app`) |
| 4 | Realtime Gateway | Streams run progress and AG-UI events to the client. | SSE `GET /runs/{run_id}/events` **and** `WS /ws` | built (`app/realtime`) |
| 5 | Document Service | Document lifecycle, versions, provenance, sensitivity, quarantine state. | `/documents`, `/documents/{id}`, `/documents/{id}/versions` | built (`app/documents`) |
| 6 | Ingestion & OCR | Validation, antivirus gate, native text before OCR, LiteParse / OCRia-nano-1, Document IR with provenance, `needs_review`. | consumes an OCR job; writes Document IR | built (`worker-ocr/worker_ocr`) |
| 7 | Agent Orchestrator | Deterministic graph execution, run state, review gate, Decision Maker workflow selection. | consumes an agent job; emits run events | built (`worker-agent/orchestrator`) |
| 8 | Agent Runtime | The individual agents as graph nodes with their own contracts and permissions — never network microservices. | node contracts in `packages/contracts/schemas/agents/` | partial — Structurer built; Analyzer / Auditor / Editor / Verifier have schemas, no implementation |
| 9 | Knowledge / RAG | Chunking, embeddings, filtered retrieval, reranking, Evidence Pack assembly. Indexes only corpora the tenant enabled. | called by orchestrator nodes | built (`worker-agent/rag`), P2 scope |
| 10 | LLM Provider Gateway | Model registry, capability detection, the three tenant modes, SSRF defence on tenant endpoints, token and cost accounting. **No silent fallback.** | `GET /models`, `PUT /providers/{id}` | built (`app/llm`); no provider activated |
| 11 | Export | Versioned, citation-bearing renders of an approved run. | `POST /exports` | partial — `report.py` + `citations.py` only; **no PDF / DOCX / JSON / CSV renderer exists** |
| 12 | GitHub Documentation | Optional push of generated documentation to a repository. | outbound GitHub API | absent — **disabled by default** |
| 13 | Observability | Metrics, logs, traces. Carries identifiers, model, token count, duration, cost, error code — nothing else. | scrape / push to Alloy | config only (`infra/observability/alloy`) |
| 14 | Privacy Service | Legal basis, retention, erasure across every store, subject rights, Privacy Center. | `POST`/`GET /privacy/rights-requests`, `GET …/{request_id}` | partial — document delete, account / tenant delete, person-data export, rectification, restriction and objection are **absent** |

## Rules that bind every entry

- Every call carries `tenant_id`, `user_id`/`service_id`, `job_id`, `run_id`, `correlation_id` —
  for security and audit only, never to score a person.
- A document can never authorize a tool. Tools pass the Tool Broker: strict schema, allowlist,
  timeout, audit.
- The Decision Maker selects a workflow. It never grants a permission, never picks a tool outside
  the allowlist, never removes a review that policy imposes.
- Fail closed: no antivirus ⇒ quarantine; unknown sensitivity ⇒ Sensitive; no legal basis and
  purpose ⇒ corpus blocked; no verified encryption at rest ⇒ no real documents.

## Divergences from the spec

1. **Orchestrator engine.** Spec 01 / 02A / 07 present a LangGraph Supervisor as *the* engine.
   `orchestrator/graph.py` defines `GraphEngine{SEQUENTIAL, LANGGRAPH}` selected by the
   `DOCAGENT_GRAPH_ENGINE` environment variable; `SequentialGraph` is the real deterministic
   runner and `langgraph_available()` is a soft probe. LangGraph is an option, not the engine.
2. **Graph roster.** `NODE_REGISTRY` (`orchestrator/nodes.py`) holds `analyse_subject`,
   `retrieve`, `profile_evidence`, `select_structure`, `refine_section_evidence`,
   `plan_section_evidence`, `render_report`, `review_gate` — a Structurer-centred report pipeline,
   not the spec's Analyzer / Auditor / Editor / Verifier fan-out.
3. **Realtime carries both transports.** Spec 12 says SSE, spec 02A says WebSocket. Both are built.
4. **Export promises renderers it does not have** (spec 02A §11).
5. **The Identity Edge ⇄ API header contract disagrees** — see
   [`06-interservice-rules.md`](06-interservice-rules.md). Deployment blocker.

Each of 1–4 needs an ADR deciding which side moves. None is written yet.

## Related

- [`02-components-and-flows.md`](02-components-and-flows.md) · [`04-deployment-units.md`](04-deployment-units.md)
- [`../contracts/README.md`](../contracts/README.md) · [`../../packages/contracts/README.md`](../../packages/contracts/README.md)
- [`../adr/README.md`](../adr/README.md) · [`../glossary.md`](../glossary.md)

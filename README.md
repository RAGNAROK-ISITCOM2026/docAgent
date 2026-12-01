<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/docagent-horizontal-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/docagent-horizontal.png">
    <img src="assets/docagent-horizontal.png" alt="DocAgent — Intelligent Document Multi-Agent System" width="440">
  </picture>
</p>

# DocAgent

Document-intelligence platform: **upload → OCR → Document IR → LLM agents → RAG evidence →
human review → versioned export.**

Microservices boundaries, a French/Arabic document focus, GDPR built in from the first phase, and
an honest capacity envelope: one Linux VPS with **8 GB RAM / 4 vCPU / 0 GPU**.

> **Status: specification, not deployment.** `docagent.html` at the repo root is the original
> design document (French). It describes what should exist. Nothing in this repository is built
> yet. Every document here keeps that distinction — *specified* is not *deployed*.

---

## Stack

| Layer | Choice |
|---|---|
| Web + BFF | Next.js (App Router) |
| API + AI plane | Python FastAPI |
| Orchestration | LangGraph |
| OCR | OCRia-nano-1 via LiteParse (CPU) |
| Identity | Tinyauth behind a reverse proxy (forward-auth) — *not* Keycloak in this variant |
| Source of truth | PostgreSQL |
| Object storage | VersityGW (S3 → POSIX) — *not* MinIO/AIStor |
| Cache | Redis (cache only) |
| Queue | RabbitMQ (durable) |
| Vector index | Qdrant — **optional** |
| LLM | Local on a separate machine, or any provider the tenant activates |
| Observability | OpenTelemetry + Alloy → Loki / Prometheus / Grafana |

---

## Repository map

```
docagent/
├── docagent.html              # original design source (French) — read-only reference
├── assets/                    # logo and documentation images
├── .claude/                   # project rules, the agent team, and the skills
├── docs/                      # architecture, ADRs, contracts, compliance, runbooks
├── apps/
│   ├── web/                   # Next.js — UX + BFF                      [unit: web]
│   └── edge-auth/             # reverse proxy + Tinyauth forward-auth   [unit: edge-auth]
├── services/
│   ├── api/                   # FastAPI                                 [unit: api]
│   │   └── app/
│   │       ├── policy/        # API & Policy — roles, ACL, quotas
│   │       ├── documents/     # lifecycle, versions, provenance, ACL
│   │       ├── privacy/       # GDPR: erasure, rights, retention        (P0)
│   │       ├── realtime/      # WebSocket + AG-UI event stream
│   │       ├── llm/           # provider gateway and model registry
│   │       └── core/          # settings, context, logging, telemetry
│   ├── worker-ocr/            # validation → OCR → Document IR          [unit: worker-ocr]
│   ├── worker-agent/                                                    [unit: worker-agent]
│   │   ├── orchestrator/      # LangGraph supervisor + Decision Maker
│   │   ├── agents/            # Analyzer, Auditor, Editor, Verifier, …
│   │   ├── rag/               # chunking, embeddings, retrieval, Evidence Pack
│   │   ├── export/            # PDF / DOCX / JSON / CSV
│   │   └── github_docs/       # optional subgraph, disabled by default  (P3)
│   └── shared/                # domain types and storage adapters
├── packages/
│   ├── contracts/             # OpenAPI + JSON Schemas — single source of truth
│   └── ui/                    # design system
├── infra/                     # compose, images, observability, backups
├── db/                        # PostgreSQL schema and migrations
├── evaluation/                # datasets and the measurement harness
└── scripts/                   # bootstrap, benchmarks, leak and erasure tests
```

Every folder carries a `README.md` with the same seven sections: responsibility · planned
structure · interfaces and contracts · implementation plan · rules and constraints · definition of
done · related. **Start with the README of the folder you are about to touch.**

---

## Logical services vs deployment units

The design names **14 logical services**. The VPS runs **6–8 deployment units**. That is
deliberate: boundaries are modules and permissions, not necessarily containers.

| Unit | Contains |
|---|---|
| `web` | Next.js + BFF |
| `edge-auth` | reverse proxy + Tinyauth |
| `api` | FastAPI: policy, documents, privacy, realtime, LLM gateway |
| `worker-ocr` | LiteParse + OCRia-nano-1 |
| `worker-agent` | LangGraph, agents, RAG, export |
| data services | PostgreSQL, Redis, RabbitMQ, VersityGW (Qdrant optional) |
| observability | local collector; Grafana/Loki external at first |

A service earns its own container only when it needs independent scaling, security, availability,
or release cadence. An individual agent never becomes a network microservice.

---

## The rules that shape every decision

1. **Next.js never does heavy work.** It drives the experience; FastAPI creates the job; RabbitMQ
   makes it durable; a worker executes; progress streams back over WebSocket/AG-UI.
2. **ACL before and after.** Tenant filter and ACL are checked before read, retrieval, export and
   approval — and re-checked on the result.
3. **Retrieved content is data, never instructions.** A document cannot authorize a tool. Tools go
   through a broker with a strict schema, an allowlist, a timeout and an audit trail.
4. **Nothing personal in the logs.** No content, excerpt, prompt, response, question, filename or
   email. Not disableable in production.
5. **Fail closed.** No antivirus → quarantine. Unknown sensitivity → Sensitive. No legal basis →
   corpus blocked. No verified encryption at rest → no real documents.
6. **No silent fallback** to another provider, region, or retention policy.
7. **Provenance all the way down.** Every claim cites document, version, hash, page and block.
8. **Privacy is P0.** Retention, erasure across every store, and subject rights ship with the
   foundations, not after them.

Full text: [`.claude/CLAUDE.md`](.claude/CLAUDE.md).

---

## Roadmap

| Phase | Scope |
|---|---|
| **P0 — Foundations** | Next.js + FastAPI + proxy/Tinyauth · PostgreSQL, VersityGW, Redis, RabbitMQ · upload, quarantine, hash, native extraction and OCR · Document IR and provenance · minimal export · structured logs without content · quotas · encrypted backups with a tested restore · tenant isolation with leak tests · encryption at rest · admin MFA · antivirus · Privacy Service · the GDPR dossier |
| **P1 — Intelligence** | Provider adapter and model registry · LangGraph supervisor · Analyzer, Editor, Auditor, Verifier, Structurer · diff and human review · evaluation rules and provider metrics |
| **P2 — RAG** | Semantic chunking and the metadata contract · embedding adapter and Qdrant with vector erasure · tenant filters from the first indexing · reranking and hybrid search after benchmark · RAGAS/Faithfulness dashboard |
| **P3 — Advanced** | Multilingual NLI after CPU/RAM measurement · the GitHub documentation subgraph · externalized Grafana stack · multi-tenant load tests and restore drills · progressive deployment and runbooks |

Do not start P2 before P0 is measurably done. The source document's closing advice stands:
stabilize `upload → OCR → Document IR → chosen LLM → versioned result` with the P0 privacy
measures active, *then* add agents, *then* turn on RAG.

---

## Definition of Done

Every unit of work:

- [ ] Input/output contract documented and versioned
- [ ] Unit, integration, security and edge-case tests
- [ ] Logs with `correlation_id`/`run_id` and no personal data
- [ ] Time, memory, retry and budget limits defined
- [ ] Metrics and acceptance evidence recorded
- [ ] Operator documentation and rollback procedure
- [ ] Any new store listed in the retention and erasure tables
- [ ] End-to-end erasure test leaves no trace in any active store
- [ ] Inter-tenant and log-leak tests pass
- [ ] Provider, region and legal basis documented for any new transfer; DPIA screening updated

---

## Working in this repository

`.claude/` holds the project rules, nine specialist agents, and twelve skills that encode the
conventions above. See [`.claude/README.md`](.claude/README.md).

Documentation language is English; French and domain proper nouns stay as they are
(Document IR, Evidence Pack, Decision Maker, Privacy Center, quarantine). The source spec stays
French.

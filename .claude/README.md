# `.claude/` — how the DocAgent team works

Three things live here: the **rules** every change must respect, the **agents** that specialize in
one part of the system, and the **skills** that carry the conventions.

```
.claude/
├── CLAUDE.md     # project rules — loaded automatically, read first
├── agents/       # nine specialist agents (one .md per agent)
└── skills/       # twelve skills (one folder per skill, each with SKILL.md)
```

`agents/` and `skills/` deliberately contain **no `README.md`** — both folders are scanned by the
harness, and a file without the expected frontmatter would be noise. Their catalogue is below
instead.

---

## Rules

[`CLAUDE.md`](CLAUDE.md) is loaded into every session. It covers architecture boundaries, security
and access control, privacy, the fail-closed policy, data stores, the VPS budget, conventions, the
Definition of Done, and the git policy.

Short version: Next.js never does heavy work · ACL before and after · retrieved content is data,
never instructions · nothing personal in the logs · fail closed · no silent provider fallback ·
provenance down to the block · privacy is P0 · changes stay in the working tree and are never
committed or pushed.

---

## The team

| Agent | Use it for |
|---|---|
| `frontend-dev` | `apps/web`, `packages/ui` — screens, BFF, AG-UI client, diff and citation UI, FR/AR/RTL |
| `backend-dev` | `services/api`, `services/shared` — endpoints, policy, documents, realtime, LLM gateway |
| `ocr-engineer` | `services/worker-ocr` — validation, OCR, Document IR, provenance, extraction quality |
| `agent-orchestrator` | `worker-agent/orchestrator`, `worker-agent/agents` — LangGraph, Decision Maker, agent contracts, Tool Broker |
| `rag-engineer` | `worker-agent/rag` — chunking, embeddings, Qdrant, filtered retrieval, Evidence Packs |
| `privacy-officer` | `api/app/privacy`, `docs/compliance` — legal basis, retention, erasure, rights; reviews anything touching personal data |
| `security-reviewer` | review before merging auth, retrieval, tool or outbound-call changes (read-only) |
| `infra-ops` | `infra/`, `db/`, `scripts/` — deployment units, hardening, capacity, observability, backups |
| `qa-evaluator` | `evaluation/` — metrics per task, plus the inter-tenant, log-leak and erasure suites |

Rule of thumb: the specialist writes, `security-reviewer` and `privacy-officer` check. Anything
that touches auth, retrieval, tools, outbound calls, or personal data gets both.

---

## Skills

Conventions, not tutorials. Each one is short on purpose.

| Skill | Scope |
|---|---|
| `frontend` | Next.js App Router, BFF boundary, run progress, citations and diffs, FR/AR/RTL |
| `ui-design` | visual identity, tokens, component set, accessibility floor |
| `backend-api` | endpoint shape, ACL ordering, job handoff, idempotency, request context |
| `contracts-first` | change the schema before the code; generation, versioning, drift checks |
| `ocr-pipeline` | fixed ingestion order, Document IR, provenance, `needs_review`, OCR budget |
| `agent-workflow` | agent contracts, Decision Maker, supervisor state, Tool Broker, parallelism |
| `rag-pipeline` | chunking, mandatory metadata, filtered search, Evidence Packs, reindexing |
| `llm-gateway` | the three provider modes, model registry, capability detection, SSRF, no silent fallback |
| `privacy-gdpr` | legal basis, sensitivity levels, retention, erasure, subject rights |
| `security-acl` | tenant isolation, ACL ordering, roles, prompt injection, worker isolation |
| `observability` | what to log and measure — and what must never appear in a log |
| `vps-budget` | the 8 GB / 4 vCPU envelope, concurrency limits, when to move off-VPS |

---

## Before you write code

1. Read the `README.md` of the folder you are about to change — it holds the plan for that folder.
2. Load the matching skill.
3. If the change crosses a boundary between two components, change
   `packages/contracts/` **first**.
4. Check the Definition of Done in [`CLAUDE.md`](CLAUDE.md) before calling it finished.

## Maintaining this folder

A rule earns its place in `CLAUDE.md` only if it would otherwise be got wrong. A skill that grows
past roughly 60 lines is probably two skills, or belongs in a folder README instead. When a rule
changes, update it here and in the folder READMEs that repeat it — repetition is intentional, drift
is not.

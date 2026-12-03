# services — backend deployment units (API plane, workers, shared library)

> Deployment unit: n-a (index over `api`, `worker-ocr`, `worker-agent`)
> Spec sections: 02, 02A, 09, 11, 14
> Phase: P0-P3

## 1. Responsibility

`services/` holds every Python backend artefact of DocAgent: the synchronous API plane, the two
asynchronous worker planes, and the shared domain library they all import. The spec describes **14
logical services**; this repository deliberately maps them onto **4 folders and 3 runnable
deployment units**, because an 8 GB / 4 vCPU VPS cannot afford 14 independent processes (spec 02A,
"Microservices logiques vs conteneurs réellement déployés"). Boundaries are expressed as Python
modules with separate permissions, settings and queues — not as containers.

**Owns**
- The deployment-unit map: which logical service lives in which folder and process.
- The rule that a logical service may only be extracted when it has an independent scaling,
  security, availability or release need.
- Shared Python packaging conventions (one `pyproject.toml` per unit, `shared` as a path dependency).
- The queue/exchange naming convention used across units.

**Does not own**
- Frontend and BFF — `../apps/web`.
- TLS, Tinyauth forward-auth and identity-header stripping — `../apps/edge-auth`.
- Cross-language contract schemas — `../packages/contracts`.
- Container/compose definitions, Alloy and Grafana wiring — `../infra`.
- SQL migrations — `../db/migrations`.
- Evaluation datasets and harness — `../evaluation`.

## 2. Planned structure

```
services/
  README.md              # this index
  api/                   # deployment unit "api": FastAPI process, 5 logical services
    app/
      policy/            # 3. API & Policy Service — authorization core
      documents/         # 5. Document Service — lifecycle, versions, provenance
      privacy/           # 14. Privacy Service — GDPR, P0
      realtime/          # 4. Realtime Gateway — WebSocket / AG-UI
      llm/               # 10. LLM Provider Gateway — multi-provider adapter
      core/              # cross-cutting runtime: settings, logging, DI, clients
  worker-ocr/            # deployment unit "worker-ocr": 6. Ingestion & OCR
  worker-agent/          # deployment unit "worker-agent": 7, 8, 9, 11, 12
    orchestrator/        # 7. Agent Orchestrator (LangGraph)
    agents/              # 8. Agent Runtime
    rag/                 # 9. Knowledge / RAG
    export/              # 11. Export Service
    github_docs/         # 12. GitHub Documentation (disabled by default)
  shared/                # importable library, no process of its own
```

### Logical service → folder → deployment unit → phase

| # | Logical service (spec 02A) | Folder | Deployment unit | Phase |
|---|---|---|---|---|
| 1 | Web / BFF (Next.js) | `../apps/web` | `web` | P0 |
| 2 | Identity Edge (proxy + Tinyauth) | `../apps/edge-auth` | `edge-auth` | P0 |
| 3 | API & Policy Service | `api/app/policy` | `api` | P0 |
| 4 | Realtime Gateway | `api/app/realtime` | `api` | P0-P1 |
| 5 | Document Service | `api/app/documents` | `api` | P0 |
| 6 | Ingestion & OCR Service | `worker-ocr` | `worker-ocr` | P0 |
| 7 | Agent Orchestrator (LangGraph) | `worker-agent/orchestrator` | `worker-agent` | P1 |
| 8 | Agent Runtime Service | `worker-agent/agents` | `worker-agent` | P1 |
| 9 | Knowledge / RAG Service | `worker-agent/rag` | `worker-agent` | P2 |
| 10 | LLM Provider Gateway | `api/app/llm` | `api` | P1 |
| 11 | Export Service | `worker-agent/export` | `worker-agent` | P0 (minimal) / P1 |
| 12 | GitHub Documentation (option) | `worker-agent/github_docs` | `worker-agent`, isolated | P3 |
| 13 | Observability Service | `../infra/observability` | `observability` | P0 |
| 14 | Privacy Service | `api/app/privacy` | `api` | P0 |

Data services (PostgreSQL, Redis, RabbitMQ, VersityGW, optional Qdrant) are the `data` unit and
live in `../infra/compose`; no folder here owns them.

## 3. Interfaces & contracts

**Inbound**
- `api`: HTTPS `/api/v1/*` from `apps/web` (BFF) through the `edge-auth` proxy only; identity
  arrives as `Remote-User` / `Remote-Groups` headers that the proxy injects and sanitises.
- `worker-ocr`: consumes `docagent.ocr.v1` (RabbitMQ), payload = object reference + document ids.
- `worker-agent`: consumes `docagent.agent.v1`, `docagent.index.v1`, `docagent.export.v1`,
  `docagent.privacy.erasure.v1`.

**Outbound**
- All units: PostgreSQL (source of truth), VersityGW S3 (objects), Redis (cache only, TTL
  mandatory), RabbitMQ (references only — never document content).
- `api` only: outbound HTTPS to the tenant-activated LLM / embedding provider.

**Events**
- Workers publish progress and terminal events to `docagent.events.v1`; `api/app/realtime` fans
  them out over WebSocket/AG-UI after writing the durable journal row in PostgreSQL.
- Every message and every call carries `tenant_id`, `user_id` or `service_id`, `job_id`, `run_id`,
  `correlation_id` — for security and audit only.

## 4. Implementation plan

### P0
- [x] Create `api`, `worker-ocr`, `worker-agent` packaging with `shared` as a path dependency.
- [ ] Freeze queue/exchange names and declare them in `shared` so no unit invents its own.
- [ ] Give each unit its own PostgreSQL role, S3 credential and RabbitMQ user (least privilege).
- [ ] Add a CI import-boundary check: `worker-*` must not import `api.app.*`, and no unit may
      import another unit's internals — only `shared`.
- [ ] Record measured RSS per unit at idle and under load; assert >= 1 GB system RAM free.

### P1
- [ ] Wire `worker-agent` to the LLM gateway through an internal API call, not a direct provider SDK.
- [ ] Add per-unit concurrency settings (`OCR_WORKER_CONCURRENCY`, `AGENT_WORKER_CONCURRENCY`).

### P2
- [ ] Add the indexing queue and vector-erasure path to the retention/erasure tables.

### P3
- [ ] Document and rehearse extraction of `realtime` and `rag` into their own units under load.

## 5. Rules & constraints

- 14 logical services, 6-8 deployment units at launch. Grouping is a budget decision, not a
  licence to blur boundaries: each module keeps its own settings, permissions and tests.
- Next.js never runs OCR, RAG batch or long generations. `api` creates the job, RabbitMQ makes it
  durable, workers execute, events stream back.
- PostgreSQL is the source of truth; Redis is cache-only with a key containing
  `tenant_id + user_id + ACL version + corpus` and a mandatory TTL; RabbitMQ carries references.
- Fail closed everywhere: no antivirus → quarantine; unknown sensitivity → Sensitive; no legal
  basis → corpus blocked; no verified encryption at rest → no real documents.
- Workers run non-root, with CPU/RAM/PID limits, temporary filesystem, and egress closed except to
  explicitly required destinations. No Docker socket, no host mounts.
- Never log API keys, cookies, document content or excerpts, prompts, LLM responses, user
  questions, filenames or emails. Not disableable in production.

## 6. Definition of Done

- [ ] Deployment-unit map and queue names documented and versioned in `../packages/contracts`.
- [ ] Unit, integration, security and edge tests per unit; inter-tenant leak test green.
- [ ] Logs carry `correlation_id` / `run_id` and contain no personal data (automated test).
- [ ] Time, memory, retry and budget limits set per unit and measured.
- [ ] Metrics (API P95, queue depth, OCR pages/min, RSS) exported with acceptance evidence.
- [ ] Operator doc and rollback procedure per unit in `../docs/runbooks`.
- [ ] Every store used by a unit appears in the retention and erasure tables of `api/app/privacy`.

## 7. Related

- [`api/`](api/README.md) — API plane and its five modules.
- [`worker-ocr/`](worker-ocr/README.md) — ingestion, OCR, Document IR (owned elsewhere).
- [`worker-agent/`](worker-agent/README.md) — LangGraph, agents, RAG, export (owned elsewhere).
- [`shared/`](shared/README.md) — domain types, Tool Broker interface, storage adapters.
- [`../apps/web`](../apps/web), [`../apps/edge-auth`](../apps/edge-auth),
  [`../packages/contracts`](../packages/contracts), [`../infra`](../infra), [`../db`](../db).
- Spec: 02 (tech choices), 02A (service catalogue and deployment units), 09 (data), 11 (VPS),
  14 (roadmap).

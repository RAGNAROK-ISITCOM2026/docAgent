# docs/architecture — Living architecture documents: context, services, flows, boundaries, capacity

> Deployment unit: n-a
> Spec sections: 01, 02, 02A, 07, 08, 09, 11
> Phase: P0-P3 (created in P0, updated whenever a boundary or unit changes)

## 1. Responsibility

This folder holds the architecture documents that must stay true as the code evolves: the system
context, the component and flow diagram, the catalogue of the 14 logical services, the mapping of
those logical services onto the 6-8 deployment units actually running, the data boundaries and
inter-service rules, the end-to-end request/job/run sequence, the trust boundaries, and the
capacity model for the 8 GB / 4 vCPU / 0 GPU VPS.

Each document states whether what it describes is specified, implemented, or deployed and
verified. The diagrams in the French source show **logical** relations; an animated arrow there
never means two tasks run at the same time, and this folder must not reproduce that ambiguity.

**Owns**
- Component inventory, responsibilities, and the interfaces between them.
- The logical-service -> deployment-unit mapping and the reason each grouping exists.
- Data boundaries: which store is the source of truth for what, and what must never be stored where.
- The sequence of a request through identity, API, queue, workers and events back to the client.
- Trust boundaries and the capacity model, including the measurement that justifies each number.

**Does not own**
- Decisions and their rationale — `../adr/` (this folder cites ADRs, never re-argues them).
- Endpoint and payload definitions — `../contracts/` and `../../packages/contracts/`.
- GDPR requirements — `../compliance/`.
- Dashboards, compose files, resource limits as configuration — `../../infra/`.
- Incident procedures — `../runbooks/`.

## 2. Planned structure

```
docs/architecture/
  README.md                        # this file
  01-system-context.md             # actors, external systems, what is outside the VPS
  02-components-and-flows.md       # component diagram + the flows, logical not temporal
  03-logical-services.md           # catalogue of the 14 logical services, responsibilities, interfaces
  04-deployment-units.md           # 14 logical services -> 6-8 units; what is grouped and why
  05-data-boundaries.md            # PostgreSQL / VersityGW / Redis / RabbitMQ / Qdrant rules
  06-interservice-rules.md         # REST vs queue vs WebSocket, identity propagation, Tool Broker
  07-request-job-run-sequence.md   # upload -> OCR -> IR -> plan -> agents -> review -> export
  08-trust-boundaries.md           # network, identity, worker isolation, untrusted-data zones
  09-capacity-model.md             # RAM/CPU budget, concurrency, back-pressure, measured numbers
  diagrams/                        # source files for every diagram (text format, reviewable)
```

## 3. Interfaces & contracts

**Inbound**
- Spec sections 01 (reference architecture), 02 (Next.js / FastAPI split), 02A (service catalogue
  and deployment units), 07 (graph execution), 08 (security), 09 (data), 11 (VPS constraints).
- Accepted ADRs from `../adr/` — an accepted ADR obliges an update here in the same change.
- Measurements from `../../evaluation/` and observability dashboards for the capacity model.

**Outbound**
- `04-deployment-units.md` is the reference for `../../infra/compose/` unit names:
  `web`, `edge-auth`, `api`, `worker-ocr`, `worker-agent`, `data`, `observability`.
- `05-data-boundaries.md` is the reference for `packages/db/migrations/` ownership and for Redis key design.
- `06-interservice-rules.md` is the reference for the correlation fields carried by every call.

**Events**
- No runtime events produced here. `02-components-and-flows.md` and `07-request-job-run-sequence.md`
  describe the AG-UI/WebSocket event flow; the event vocabulary itself is owned by `../contracts/`.

## 4. Implementation plan

### P0
- [x] Write `01-system-context.md`: users, roles, the reverse proxy, Tinyauth, external LLM and
      embedding providers, external backup/observability, and what is deliberately off the VPS.
- [x] Write `03-logical-services.md` with all 14 entries: Web/BFF, Identity Edge, API & Policy,
      Realtime Gateway, Document Service, Ingestion & OCR, Agent Orchestrator, Agent Runtime,
      Knowledge/RAG, LLM Provider Gateway, Export, GitHub Documentation (option, disabled by
      default), Observability, Privacy Service — each with responsibilities and interfaces.
- [x] Write `04-deployment-units.md` with the MVP grouping and the extraction criteria.
- [x] Write `05-data-boundaries.md` with the "do not store here" column for each store.
- [x] Write `06-interservice-rules.md` including the mandatory correlation fields.
- [x] Write `08-trust-boundaries.md`: proxy strips injected `Remote-*` headers, workers non-root
      with no Docker socket and closed egress, retrieved content is untrusted data.
- [x] Write `09-capacity-model.md` with the initial policy and empty "measured" columns.
- [x] Add `02-components-and-flows.md` and `diagrams/` sources; mark flows as logical.

### P1
- [x] Write `07-request-job-run-sequence.md` end to end once LangGraph and the agents exist.
- [ ] Fill the measured columns of `09-capacity-model.md` from real OCR and API runs.

### P2
- [ ] Add the RAG indexing and retrieval paths to the flows and the data boundaries.
- [ ] Document the Qdrant activation condition and the externalisation option.

### P3
- [ ] Document the extraction of any service that left its MVP unit, with the trigger that caused it.
- [ ] Document the externalised Grafana/Loki topology and its data-transfer consequences.

## 5. Rules & constraints

- **Every call carries `tenant_id`, `user_id`/`service_id`, `job_id`, `run_id` and
  `correlation_id` — for security and audit only.** Never for profiling, ranking, or evaluating
  individuals; per-person metrics are forbidden, aggregates only.
- **Boundaries now, 6-8 deployment units at launch.** Extract a logical service into its own unit
  only when it needs independent scaling, security, availability, or release cadence. Agents are
  LangGraph nodes with their own contracts and permissions, never network microservices.
- Next.js never runs OCR, RAG batch, or long generations: it drives UX, FastAPI creates the job,
  RabbitMQ makes it durable, workers execute, events stream back over WebSocket/AG-UI.
- ACL and tenant filter are checked **before** retrieval/read/export/approval **and** after results.
- PostgreSQL is the source of truth. Redis is cache-only with a mandatory TTL and a key containing
  `tenant_id` + `user_id` + ACL version + corpus. RabbitMQ carries references, never content.
- Fail closed: no antivirus means the file stays in quarantine; unknown sensitivity is treated as
  Sensitive; no legal basis blocks the corpus; no verified encryption at rest means no real documents.
- No automatic fallback from a local LLM to an external provider, or to a provider the tenant has
  not activated.
- Keep at least 1 GB of system RAM free; OCR worker concurrency starts at 1; CPU priority to the
  API; back-pressure above the queue threshold.
- Diagrams live as reviewable text sources in `diagrams/`; a binary image alone is not accepted.

## 6. Definition of Done

- [ ] Every document names the spec sections it expands and its status (specified/implemented/deployed).
- [ ] The logical-service catalogue and the deployment-unit mapping agree with `../../infra/compose/`.
- [ ] Data boundaries list, for each store, what must never be stored in it.
- [ ] The correlation fields and the ACL-before-and-after rule appear in the inter-service document.
- [ ] Capacity numbers are either marked "proposed" or carry a measurement date and method.
- [ ] Trust boundaries document the untrusted-data zones and the Tool Broker position.
- [ ] Each document links the ADRs that constrain it and the runbooks that operate it.
- [ ] Any new storage introduced here is added to the retention and erasure tables in `../compliance/`.

## 7. Related

- [../adr/](../adr/) — decisions behind these documents
- [../contracts/](../contracts/) — endpoints, events, queue and agent contracts (spec 12)
- [../compliance/](../compliance/) — retention, erasure, sensitivity rules (spec 08A)
- [../runbooks/](../runbooks/) — how the operator runs what is described here
- [../../infra/](../../infra/) — compose files, resource limits, observability stack
- [../../evaluation/](../../evaluation/) — the measurements the capacity model depends on

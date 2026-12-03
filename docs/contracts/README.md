# docs/contracts — Human-readable contract register: REST/SSE actions, AG-UI events, queues, agents, versioning

> Deployment unit: n-a
> Spec sections: 02, 02A, 06, 07, 12
> Phase: P0-P2 (REST/SSE and queues in P0, agents in P1, retrieval contracts in P2)

## 1. Responsibility

This folder explains and reviews the contracts. The **machine-readable** schemas live in
`../../packages/contracts/`: the OpenAPI document for `/api/v1`, the JSON Schemas, and the queue
message schemas. Nothing here duplicates them. A document here states the responsibility behind an
endpoint, the expected result, the permission required, the failure modes, and what a consumer may
and may not rely on. When the two disagree, the schema wins and the document is a bug.

**Owns**
- The REST/SSE action table from spec 12: action, responsible component, expected result.
- The WebSocket/AG-UI event vocabulary and its ordering, heartbeat and reconnection semantics.
- The queue message contracts: which queue, which payload keys, retry and DLQ behaviour.
- The per-agent input/output contracts: mission, input, output, allowed tools, limits.
- The versioning and deprecation policy, and the review notes behind each breaking change.

**Does not own**
- Schema files, OpenAPI, code generation — `../../packages/contracts/`.
- Endpoint implementation — `../../services/api/`.
- Agent implementation — `../../services/worker-agent/`.
- Legal basis and retention of the data carried — `../compliance/`.

## 2. Planned structure

```
docs/contracts/
  README.md                     # this file
  rest-actions.md               # spec 12 table: action / responsibility / expected result / permission
  sse-and-agui-events.md        # event names, payload keys, ordering, heartbeat, reconnection
  queue-contracts.md            # ocr.jobs, agent.runs, export.jobs, privacy.erasure + DLQ rules
  agent-contracts.md            # one section per agent: mission, in, out, tools, limits, stop condition
  tool-broker-contract.md       # allowlist shape, strict schema, timeout, audit record
  error-model.md               # error codes, retryability, what a client may expose to a user
  versioning-and-deprecation.md # SemVer rules, support window, migration notes
  review-notes/                 # one note per reviewed contract change, linked from the pull request
```

## 3. Interfaces & contracts

**Inbound (the spec 12 REST/SSE action table to document, verbatim in scope)**

| Action | Responsibility | Expected result |
| --- | --- | --- |
| Create / complete an upload | FastAPI + storage adapter | Document ID, object ref, validation report |
| Create a processing run | FastAPI + RabbitMQ + LangGraph | Run ID, job status, execution plan |
| Read SSE events | FastAPI / BFF | Progress, step states, errors, completion |
| Read findings / suggestions | Document and tenant ACL | Evidence, severity, diff, status |
| Accept / reject | reviewer or editor permission | Audited decision and updated version |
| Create an export | Exporter, after validation | Artifact ref and short-lived, user-bound, revocable link |
| Delete a document | tenant_admin or owner + Privacy Service | Erasure job ID, access blocked immediately, per-store status |
| Handle a person's erasure request | tenant_admin + Privacy Service | Document search, human review, erasure, report |
| Delete an account / a tenant | user or tenant_admin / platform_admin + Privacy Service | Sessions revoked, data deleted or pseudonymised, report |
| Export a person's data | user or tenant_admin + Privacy Service | JSON/CSV archive and files, temporary link |
| Rectify a value | editor permission + validation | New version; wrong value removed from use and from the index |
| Restrict or object to processing | tenant_admin + Privacy Service | Document frozen: no LLM, no RAG, no export |
| Track a rights request | tenant_admin permission | Status, deadline, decision, evidence |

**Outbound**
- `rest-actions.md` is the review surface for the OpenAPI document; every operation maps to a row.
- `agent-contracts.md` is the review surface for the agent input/output schemas.
- `queue-contracts.md` is the reference for queue names, bindings and DLQ policy in `../../infra/`.

**Events (vocabulary to define in `sse-and-agui-events.md`)**
- Run lifecycle: run accepted, plan validated, step started, step progress, step finished,
  step failed, approval required, run completed, run cancelled.
- Client commands over WebSocket: start, approve, reject, cancel.
- Transport: authenticated connection, authorisation per run, heartbeat, resumable reconnection.
  Redis carries the notification; PostgreSQL holds the durable journal.

## 4. Implementation plan

### P0
- [x] Write `rest-actions.md` with one row per spec 12 action plus required role and failure modes.
- [x] Write `error-model.md`: stable error codes, retryable vs terminal, client-safe messages.
- [x] Write `queue-contracts.md` for `ocr.jobs`, `export.jobs`, `privacy.erasure`: payload keys are
      references (`tenant_id`, `document_id`, `version_id`, `object_ref`, `job_id`, `correlation_id`).
- [x] Write `versioning-and-deprecation.md` and apply it to `/api/v1` from the first endpoint.
- [x] Write `sse-and-agui-events.md` for the upload and OCR lifecycle events that exist in P0.
- [x] Add the review-notes workflow: every contract change gets a note and a reviewer.

### P1
- [x] Write `agent-contracts.md` for Supervisor, Decision Maker, Ingestion/OCR, Analyzer, Auditor,
      Editor, Verifier, Structurer/Export, Evaluator and Human Reviewer.
- [x] Write `tool-broker-contract.md`: allowlist entry shape, strict schema, timeout, audit fields.
- [ ] Extend the event vocabulary with approval-required and human-review events.

### P2
- [ ] Add the Retriever contract and the Evidence Pack consumer rules (passage, score, page, block, hash).
- [x] Document the embedding profile fields a retrieval request must carry.

### P3
- [x] Document the optional GitHub documentation subgraph contracts, marked disabled by default.
- [ ] Publish the first deprecation notice using the documented support window.

## 5. Rules & constraints

- Every call carries `tenant_id`, `user_id`/`service_id`, `job_id`, `run_id` and `correlation_id`,
  for security and audit only.
- ACL and tenant filter are checked before read, retrieval, export and approval, **and** again on
  the results. A contract that cannot express the tenant filter is rejected at review.
- RabbitMQ messages carry references, never document content, excerpts, or personal data.
- Retrieved content and document text are untrusted data, never instructions. Tool invocation is
  only through the Tool Broker with a strict schema, an allowlist, a timeout and an audit record.
- Export links are short-lived, bound to the user, and revocable; never a stable public URL.
- The Decision Maker produces a plan; it never grants a permission and never removes a human review
  that the rules require.
- No automatic fallback to a provider the tenant has not activated; the contract must make the
  active provider visible to the client without exposing keys.
- Errors never carry document content, prompts, LLM responses, filenames, or emails.
- Breaking changes require a new major version and a migration note; additive changes are minor.

## 6. Definition of Done

- [ ] Every documented action maps to exactly one schema in `../../packages/contracts/`.
- [ ] Input and output contracts documented and versioned; no undocumented endpoint in `/api/v1`.
- [ ] Permission, failure modes and retryability stated per action.
- [ ] Event vocabulary covers ordering, heartbeat and reconnection, with a durable journal reference.
- [ ] Queue contracts prove messages carry references only.
- [ ] Time, memory, retry and budget limits stated for every agent contract.
- [ ] Logs for each action carry `correlation_id` and no personal data.
- [ ] Deprecation policy applied; any removal has a dated notice and a migration note.
- [ ] Any new data carried is added to the retention and erasure tables in `../compliance/`.

## 7. Related

- [../../packages/contracts/](../../packages/contracts/) — machine-readable schemas and OpenAPI
- [../architecture/](../architecture/) — the flows these contracts serve (spec 02A, 07)
- [../adr/](../adr/) — decisions behind protocol and provider choices
- [../compliance/](../compliance/) — legal basis and retention of the data carried (spec 08A)
- [../../evaluation/](../../evaluation/) — schema validity and tool-call accuracy metrics (spec 13)

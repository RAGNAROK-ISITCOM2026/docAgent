# api — FastAPI deployment unit: public REST, policy, documents, privacy, realtime, LLM gateway

> Deployment unit: api
> Spec sections: 02, 02A, 08, 08A, 09, 11, 12
> Phase: P0-P1

## 1. Responsibility

`api` is the single FastAPI process that hosts five of the spec's logical services as separate,
independently-permissioned Python modules: API & Policy (3), Realtime Gateway (4), Document
Service (5), LLM Provider Gateway (10) and Privacy Service (14). It is the only place where a
browser-originated request becomes authorized business action: it validates every input and output
with Pydantic, enforces tenant isolation and ACL, applies quotas and idempotency, writes
PostgreSQL state, and publishes durable commands to RabbitMQ. It executes no OCR, no RAG batch and
no long generation itself.

**Owns**
- The versioned public surface `/api/v1` and its OpenAPI document.
- The app factory, router registration, middleware order and dependency graph.
- Request-level authorization, quota and rate-limit decisions.
- Job and run creation, idempotency keys, and the RabbitMQ publish.
- The trust rule for identity headers forwarded by `edge-auth`.

**Does not own**
- Authentication, session and header stripping — `../../apps/edge-auth`.
- OCR and Document IR production — `../worker-ocr`.
- LangGraph graph execution, agents, retrieval and export rendering — `../worker-agent`.
- Domain types and storage adapter implementations — `../shared`.
- Schema contracts shared with the frontend — `../../packages/contracts`.

## 2. Planned structure

```
api/
  pyproject.toml           # unit packaging; shared as path dependency
  app/
    main.py                # ASGI entrypoint, lifespan, router mount
    factory.py             # create_app(): middleware order, DI wiring
    api_v1.py              # /api/v1 router aggregation and version pinning
    policy/                # 3. API & Policy Service — roles, ACL, quotas
    documents/             # 5. Document Service — lifecycle, versions, provenance
    privacy/               # 14. Privacy Service — GDPR, P0
    realtime/              # 4. Realtime Gateway — WebSocket / AG-UI
    llm/                   # 10. LLM Provider Gateway — provider registry, SSRF defence
    core/                  # settings, logging, context, DI, DB/Redis/RabbitMQ clients
    jobs/                  # job + run creation, idempotency, RabbitMQ publisher
    errors.py              # error envelope and exception handlers
  tests/
    unit/                  # routers, validators, policy decisions
    integration/           # DB + queue round-trips with testcontainers
    security/              # inter-tenant leak, header spoofing, SSRF, log redaction
  openapi/
    v1.json                # generated, committed, diff-reviewed per release
```

## 3. Interfaces & contracts

**Inbound** — HTTPS from `apps/web` (BFF) through the `edge-auth` proxy only. Identity arrives as
`Remote-User`, `Remote-Groups`, `Remote-Email`; these are trusted **only** when the peer address is
inside the trusted proxy network (`API_TRUSTED_PROXY_CIDRS`). From any other source they are
dropped before routing, not merely ignored.

**Outbound** — PostgreSQL (reduced pool), VersityGW S3, Redis (cache only), RabbitMQ publish, and
outbound HTTPS to the tenant-activated LLM / embedding provider via `app/llm`.

**Events** — consumes `docagent.events.v1`, persists the durable journal row, then fans out over
`/api/v1/ws` as AG-UI events.

### Endpoint contract (spec 12)

| Action | Endpoint | Permission | Expected result |
|---|---|---|---|
| Create upload session | `POST /api/v1/documents/uploads` | editor | `upload_id`, object ref, constraints |
| Complete upload | `POST /api/v1/documents/uploads/{upload_id}/complete` | editor | `document_id`, object ref, validation report |
| List / search library | `GET /api/v1/documents` | reader | paged metadata, OCR status, tags, favourites |
| Read document + versions | `GET /api/v1/documents/{document_id}` | reader (ACL) | metadata, versions, content hash, sensitivity |
| Create processing run | `POST /api/v1/runs` | editor | `run_id`, job status, execution plan |
| Read run status | `GET /api/v1/runs/{run_id}` | reader (ACL) | step states, timings, budgets consumed |
| Stream events | `GET /api/v1/runs/{run_id}/events` (SSE) + `WS /api/v1/ws` | per-run authorization | progress, step states, errors, completion |
| Read findings / suggestions | `GET /api/v1/runs/{run_id}/findings` | reader + document ACL | evidence, severity, diff, status |
| Accept / reject a patch | `POST /api/v1/suggestions/{id}/decision` | reviewer or editor | audited decision, new version |
| Ask a document question | `POST /api/v1/qa` | reader (ACL, corpus) | answer with page/block citations or "insufficient evidence" |
| Create export | `POST /api/v1/exports` | editor, after required validation | artifact ref + short-lived, user-bound, revocable link |
| Delete a document | `DELETE /api/v1/documents/{document_id}` | tenant_admin or owner + Privacy | erasure `job_id`, access blocked immediately, per-store status |
| Handle a data-subject erasure request | `POST /api/v1/privacy/requests/erasure` | tenant_admin + Privacy | search across documents, human review, erasure, proof report |
| Delete account / tenant | `DELETE /api/v1/accounts/{id}` · `DELETE /api/v1/tenants/{id}` | user / tenant_admin / platform_admin + Privacy | sessions revoked, data deleted or pseudonymised, report |
| Export a person's data | `POST /api/v1/privacy/requests/access` | user or tenant_admin + Privacy | JSON/CSV archive + files, temporary link |
| Rectify a value | `POST /api/v1/documents/{document_id}/rectifications` | editor + validation | new version; wrong value removed from use and index |
| Restrict / object to processing | `POST /api/v1/privacy/requests/restriction` | tenant_admin + Privacy | document frozen: no LLM, no RAG, no export |
| Track a rights request | `GET /api/v1/privacy/requests/{request_id}` | tenant_admin | status, deadline, decision, proof |
| Configure providers / budgets | `PUT /api/v1/admin/providers/{provider_id}` | tenant_admin (MFA) | activation logged as documented tenant instruction |

Idempotency: every POST that creates a job, run, export or privacy request requires an
`Idempotency-Key` header; the key is stored with `(tenant_id, route, request_hash)` and a replay
returns the original response instead of creating a second job.

## 4. Implementation plan

### P0
- [ ] `create_app()` with ordered middleware: correlation id → identity trust → request context →
      structured logging → quota → error envelope.
- [ ] Reject `Remote-*` headers from outside `API_TRUSTED_PROXY_CIDRS` with a security-audit log line.
- [ ] Pydantic request and response models for every route; `response_model` mandatory, no bare dicts.
- [ ] `/api/v1` router with an explicit deprecation policy; commit `openapi/v1.json` in CI.
- [ ] Idempotency table + dependency; replay test for upload, run, export, erasure.
- [ ] Per-tenant quotas (documents/day, pages/day, max file size, max pages, max run duration) and
      per-user rate limits in Redis with mandatory TTL.
- [ ] Job creation: PostgreSQL row first, then RabbitMQ publish with publisher confirms; references
      only, never content.
- [ ] Back-pressure: return `429` with `Retry-After` when queue depth exceeds the operational
      threshold.
- [ ] Bound web workers (`API_WEB_CONCURRENCY`, `API_WORKER_MAX_REQUESTS`) and reduce the
      PostgreSQL pool (`API_DB_POOL_SIZE`, `API_DB_MAX_OVERFLOW`) to protect VPS memory.
- [ ] Error envelope `{code, message, correlation_id, details?}` with no leaked internals.

### P1
- [ ] Mount `app/llm` behind tenant provider activation; cost and token metrics per run.
- [ ] Run-scoped WebSocket authorization and AG-UI event contract.

### P2
- [ ] `POST /api/v1/qa` wired to the retrieval service with ACL pre-filter and post-filter.

### P3
- [ ] Measure and document extraction of `realtime` into its own unit.

## 5. Rules & constraints

- Identity headers are trusted only from the proxy network; everything else is a spoofing attempt
  and is logged as such.
- ACL + tenant filter are checked **before** read, retrieval, export and approval, **and again**
  after results are assembled.
- Every request builds a context carrying `tenant_id`, `user_id`/`service_id`, `job_id`, `run_id`,
  `correlation_id`; nothing reaches a repository without it.
- No long work in a request: the HTTP handler validates, authorizes, persists and publishes.
- Redis is cache-only; the cache key includes `tenant_id + user_id + ACL version + corpus` and a
  TTL. Without that key shape, no caching at all.
- Never log API keys, cookies, document content or excerpts, prompts, LLM responses, user
  questions, filenames or emails.
- Keep >= 1 GB system RAM free: bounded web workers, reduced DB pool, output caps, streaming
  responses for large payloads.

## 6. Definition of Done

- [ ] `openapi/v1.json` documented, versioned and diff-reviewed; breaking change = new version.
- [ ] Unit, integration, security and edge tests; header-spoofing, inter-tenant and idempotency
      replay tests green.
- [ ] Logs carry `correlation_id` and `run_id`, contain no personal data (automated injection test).
- [ ] Timeouts, memory caps, bounded retries and per-tenant budgets configured and measured.
- [ ] Metrics exported: API P95/P99, 4xx/5xx rate, quota rejections, queue depth, RSS.
- [ ] Operator doc and rollback procedure in `../../docs/runbooks`.
- [ ] Every store touched by a route listed in the privacy retention and erasure tables.

## 7. Related

- [`app/policy/`](app/policy/README.md) · [`app/documents/`](app/documents/README.md) ·
  [`app/privacy/`](app/privacy/README.md) · [`app/realtime/`](app/realtime/README.md) ·
  [`app/llm/`](app/llm/README.md) · [`app/core/`](app/core/README.md)
- [`../shared/`](../shared/README.md), [`../worker-ocr/`](../worker-ocr/README.md),
  [`../worker-agent/`](../worker-agent/README.md), [`../../apps/edge-auth`](../../apps/edge-auth)
- Spec: 02 (responsibility split), 02A (api unit contents), 08 (authorization), 08A (privacy),
  11 (VPS sizing), 12 (endpoint contracts).

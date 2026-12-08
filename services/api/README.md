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
- The service-to-service surface `/internal/v1`, and the separate trust rule that guards it.
- The app factory, router registration, middleware order and dependency graph.
- Request-level authorization, quota and rate-limit decisions.
- Job and run creation, idempotency keys, and the RabbitMQ publish.
- The trust rule for identity headers forwarded by `edge-auth`.
- The composition root: every adapter, and whether it is real or provisional.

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
outbound HTTPS to the tenant-activated LLM / embedding provider via `app/llm`. Qdrant over HTTP
only when `QDRANT_URL` is set, and only to erase a document's points (`core/qdrant_points.py`).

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
| Read findings | `GET /api/v1/runs/{run_id}/findings` | `finding:read` + run ACL | evidence, severity, status, derived counts |
| Read the claim-level analysis | `GET /api/v1/runs/{run_id}/analysis` | `analysis:read` + run ACL | claims with their three-way `support`, plus coverage |
| Resolve a document to its runs | `GET /api/v1/documents/{document_id}/runs` | `analysis:read` + document ACL | `run_id[]`; identifiers only, no run content |
| Accept / reject blocks | `POST /api/v1/reports/{run_id}/patch` | `report:patch` (reviewer / editor / tenant_admin) | a new `ReportVersion` at `head + 1`; a rejected block stays in it |
| Restore an earlier version | `POST /api/v1/reports/{run_id}/restore` | the same | a new version copied from `target_version`; never a rewind |
| Read the version history | `GET /api/v1/reports/{run_id}/versions[/{version}]` | reader (ACL) | the chain of versions and the decisions standing against each |
| List / read provider activations | `GET /api/v1/admin/providers[/{provider_id}]` | tenant_admin + `provider:admin` | the tenant's activations, active or not. No key material — the shape has no field for one |
| View a version's original PDF | `GET /api/v1/documents/{document_id}/versions/{version_id}/original` | `document:read` (any sensitivity), re-checked after the read; frozen, erasure-blocked, erased, quarantined or not-accepted refused | the PDF as `Content-Disposition: attachment` (no filename) with `Content-Security-Policy: sandbox; default-src 'none'`, `no-store`, `nosniff` — fetched by the viewer, never rendered on our origin when opened directly; 409 `original_not_pdf` for another upload type (`app/documents/original.py`) |

The findings row previously described a route that did not exist, and the accept/reject row named
`POST /api/v1/suggestions/{id}/decision`, which also did not. The patch is **report-scoped**
instead, because `apps/web/components/review/SectionDiff.tsx` diffs on `section_id` and
`ReportView.tsx` recorded that per-block choices stayed local "until a patch contract exists to
submit them against". A finding-level counterpart is still unbuilt. See
[`app/jobs/README.md`](app/jobs/README.md) §2 for the four properties the patch vocabulary gets
from its shape, and why `Analysis` is run-scoped rather than document-scoped.
| Ask a document question | `POST /api/v1/qa` | reader (ACL, corpus) | answer with page/block citations or "insufficient evidence" |
| Create export | `POST /api/v1/exports` | editor, after required validation | `Job`; the render is a worker's work, never inline |
| Fetch an export artefact | `GET /api/v1/exports/{export_id}` | editor + **every source re-checked at download time** | the bytes under the format's own media type, `ETag` = content hash |
| Read an export manifest | `GET /api/v1/exports/{export_id}/manifest` | editor + the same re-check | what was exported, from which sources, and its hash. No URL, no token |
| Ask the assistant | `POST /api/v1/assistant/messages` (`Idempotency-Key`) | `qa:ask`; with `document_id`, the document ACL BEFORE storing; tenant + per-user hourly quotas, the tenant's daily LLM cost/token ceiling, back-pressure on `assistant.reply` | 202 `AssistantMessage` (`queued`); `assistant.reply` published with the message id only (ADR 0023). 409 `conversation_document_mismatch`, 422 `asker_not_registered`, 429 quota/back-pressure |
| Read an assistant message | `GET /api/v1/assistant/messages/{message_id}` | `qa:ask`, the sender only (other user or tenant: 404); the document re-checked | the message and, once `answered`, its reply (`reviewed: false`) |
| Configure a corpus | `GET`/`PUT`/`DELETE /api/v1/admin/corpora[/{corpus_id}]` | tenant_admin | the corpus -> document-type mapping the legal-basis gate resolves through |
| Delete a document | `DELETE /api/v1/documents/{document_id}` | tenant_admin or owner + Privacy | erasure `job_id`, access blocked immediately, per-store status |
| Handle a data-subject erasure request | `POST /api/v1/privacy/requests/erasure` | tenant_admin + Privacy | search across documents, human review, erasure, proof report |
| Delete account / tenant | `DELETE /api/v1/accounts/{id}` · `DELETE /api/v1/tenants/{id}` | user / tenant_admin / platform_admin + Privacy | sessions revoked, data deleted or pseudonymised, report |
| Export a person's data | `POST /api/v1/privacy/requests/access` | user or tenant_admin + Privacy | JSON/CSV archive + files, temporary link |
| Rectify a value | `POST /api/v1/documents/{document_id}/rectifications` | editor + validation | new version; wrong value removed from use and index |
| Restrict / object to processing | `POST /api/v1/privacy/requests/restriction` | tenant_admin + Privacy | document frozen: no LLM, no RAG, no export |
| Track a rights request | `GET /api/v1/privacy/requests/{request_id}` | tenant_admin | status, deadline, decision, proof |
| Configure providers / budgets | `PUT /api/v1/admin/providers/{provider_id}` | tenant_admin (MFA) | activation logged as documented tenant instruction |

Idempotency: every POST that creates a job, run, export or privacy request requires an
`Idempotency-Key` header; the key is derived from `(tenant_id, user_id, route, client_key)`, stored
with the request hash, and a replay returns the original response instead of creating a second job.
The subject is in the key deliberately: with only `(tenant_id, route, client_key)` two different
users of one tenant who sent the same key collided and the second was served the first user's
`Job` — a same-tenant cross-user read. `POST /documents` accepts the header but does not yet
require it (the contract has it absent); without one a retried upload is not deduplicated and the
route logs `document.upload.not_idempotent`.

### Internal surface (service-to-service only)

| Action | Endpoint | Caller | Expected result |
|---|---|---|---|
| Read the stored run command | `GET /internal/v1/runs/{run_id}/command` | `worker-agent` | `RunInput` envelope: request, policy, plan, roles, acl_version |
| Claim a run for one delivery | `POST /internal/v1/runs/{run_id}/claim` | `worker-agent` | `{claimed}`; `false` **only** for an already-settled run, `423` for a live lease |
| Report a run outcome | `PATCH /internal/v1/runs/{run_id}` | `worker-agent` | run state updated, one AG-UI event appended, `{accepted, sequence}` |
| Report an OCR result | `PATCH /internal/v1/documents/{document_id}/versions/{version_id}/ocr` | `worker-ocr` | version state updated under the document state machine, one event, `{accepted, sequence}` |
| Read an export's source PDF (theme `original`) | `GET /internal/v1/exports/{export_id}/source` | `worker-export` | the run's original PDF, only to the worker holding the export's live lease (`running`, `lease_holder`), read as the requester: ACL (`document:read` + `export:create`, so freeze and open erasure refuse) before and after the read, approved review, `ready`/`needs_review` only, never Sensitive (409 `source_sensitive`), digest-verified, <= 6 MiB, `Cache-Control: no-store`, `X-Document-Id` / `X-Version-Id` / `X-Content-Sha256`; 404 unknown / other tenant / ACL denied (never 403), 409 `export_not_leased` / `review_required` / `source_*`, 503 storage (`app/internal_export_source.py`) |
| Read an assistant message's context | `GET /internal/v1/assistant/messages/{message_id}/context` | `worker-agent` | the user's words, last 10 turns (same user, same document, each re-checked readable), roles (after a current-membership check), locale, the LLM target (`resolve_llm_target`) or a refusal code, and — if the user may read the document now — <= 40 blocks / 24 000 chars; served block ids recorded. 404 unknown / other tenant, 409 `message_settled` (also for a turn timed out after 10 min) (`app/assistant/internal.py`) |
| Store an assistant reply | `PUT /internal/v1/assistant/messages/{message_id}/reply` | `worker-agent` | `{state: answered, text, citations[block_id], action, model_id}` or `{state: failed|unavailable, error_code}`; unserved citations and disallowed/unreadable actions dropped; write-once (`stored: false` on a repeat) |

This surface is **never edge-reachable**, and that is enforced rather than assumed:

- `core.middleware` routes every path under `/internal/v1` through `identity.internal_principal`,
  which requires the peer inside `API_INTERNAL_PEER_CIDRS` **and** a `Remote-Service` named in
  that surface's allowlist, and refuses any request carrying `Remote-User`.
- `Settings.__post_init__` refuses to start when `API_INTERNAL_PEER_CIDRS` overlaps
  `API_TRUSTED_PROXY_CIDRS`, so a request that came through `edge-auth` cannot satisfy the peer
  check even if a reverse-proxy rule is missing.
- Both allowlists are empty by default: the surface is off until an operator turns it on.
- The routes are `include_in_schema=False`; the public OpenAPI document describes the browser
  plane, and this is not it.
- No `RequestContext` is built from a header here. A worker has no tenant membership and no role,
  so `resolve_identity` would refuse it — correctly. The tenant is a property of the job the
  worker names: each route takes `tenant_id`, re-reads the row under a tenant-scoped query, and
  answers 404 for "no row for that tenant", which is the same answer a wrong tenant gets.

## 4. Implementation plan

> **Status (verified 2026-12-03, wave 1)** — the unit is packaged (`pyproject.toml`,
> `docagent-api`, path dependency on `../shared`), **678 tests pass**, and `ruff check` /
> `ruff format --check` are clean. fastapi 0.165 is installed, `create_app()` builds, and the
> public OpenAPI document has 16 paths; the three `/internal/v1` routes are mounted and
> deliberately excluded from it.
>
> **What changed in this wave.** `asyncpg` was installed but declared in no `pyproject`, so
> `wire()` raised `missing_driver` and the app could not start — it is now an `[adapters]` extra
> with `uv.lock` regenerated. `POST /documents` no longer fabricates a `job_id`: it scans, gates,
> persists the document and its first version through the repository port, creates a real job row
> and publishes `ocr.extract` — or holds the row unpublished when the quarantine gate says so.
> `antivirus.scan_or_unavailable` had zero callers and the route hardcoded `PENDING`; a clamd
> adapter now exists behind the `Scanner`/`StreamScanner` ports and **an absent scanner produces
> `UNAVAILABLE`, which quarantines**. `LoggingPublisher` discarded every message; `AmqpPublisher`
> (aio-pika, publisher confirms, persistent, three bounded attempts) replaces it. `queue_depth`
> was the literal `0`, so back-pressure was unreachable; it is a passive queue declare read per
> request, and an unreadable queue counts as over the threshold. Both job routes passed `used=0`,
> so no per-period quota could trip; all four job-creating paths now call
> `policy.consume_usage_quota` against a Redis counter. The realtime socket validated, authorised,
> **memoised as executed** and acknowledged commands while doing nothing — `realtime/execution.py`
> implements the `Executor` and `ws_router` passes it, so `emit()` finally has a production caller
> and the journal is written. Six adapters that every one of eleven business routes needed were
> never registered; all twenty are now wired.
>
> **What is still missing is the transport seam and four Postgres repositories.** `main.py`,
> `factory.py`, `api_v1.py`, the `*/router.py` modules, `core/middleware.py` and `core/health.py`
> are still imported by no test; `httpx` is installed now, so `TestClient` tests are reachable and
> are teammate H's. The document, job, event-journal and idempotency repositories are still
> in-process dicts, and **not for want of effort**: `db/migrations` types the id columns as
> `sa.Uuid()` while ADR 0019 makes resource ids opaque prefixed strings, `documents` has no
> `corpus_id` and no ACL relation, `documents.original_filename` is `NOT NULL` where this plane
> keeps no filename, and no idempotency, report, run-command or provider-activation table exists.
> The composition root names each of them and production refuses to start while any remains.

**Lint and type gates.** `ruff check` and `ruff format` are clean. `mypy` runs `strict` and is
clean, but only when invoked from this directory (`cd services/api && mypy app tests`) or with
`--config-file services/api/pyproject.toml`: mypy reads config from the current directory only, so
running it from the repo root silently drops `strict` and every override below. **Unverified as of
2026-12-03**: the repo `.venv` cannot run mypy (`ModuleNotFoundError: librt.internal`), so the
"clean" claim rests on CI, not on a local run. Two waivers are
declared in `pyproject.toml`, both consequences of fastapi being an optional extra:
`ignore_missing_imports` for `fastapi.*`, and `untyped-decorator` for the seven modules whose route
decorators then resolve to `Any`. Both were meant to disappear once fastapi is installed — it now
is, and both waivers are **still in `pyproject.toml`**: they should be deleted and `mypy` re-run.
No other check is relaxed anywhere in this unit.

### P0
- [ ] `create_app()` with ordered middleware: correlation id → identity trust → request context →
      structured logging → error envelope. *(written and importable — fastapi 0.165 is installed and
      `create_app()` builds a 16-path OpenAPI document — but `app/factory.py` and
      `app/core/middleware.py` have no test, so the order is unproven.)*
- [x] Reject `Remote-*` headers from outside `API_TRUSTED_PROXY_CIDRS` with a security-audit log line.
      *(refusal and header-stripping proven by 12 assertions; the `_log.security` call that records
      the attempt sits in the untested `core/middleware.py`.)*
- [ ] Pydantic request and response models for every route; `response_model` mandatory, no bare dicts.
      *(true today — 17 of 18 routes carry a `response_model`, the SSE stream being the exception —
      but no test asserts it, so a new bare-dict route would pass CI.)*
- [ ] `/api/v1` router with the version pinned in one place; `openapi/v1.json` still to be generated.
      *(`app/__init__.py:4` is the single pin; no test asserts it and no document is generated.)*
- [x] Idempotency key derivation, request hash, replay and conflict; the store is a port.
- [x] Per-tenant quotas (documents/day, pages/day, max file size, max pages, max run duration);
      the Redis counter uses the mandatory scoped key with a mandatory TTL. *(`policy/usage.py` is
      the predicate, `composition.RedisUsageCounter` the storage: `INCRBY` + `EXPIRE NX` in one
      pipeline so the check is atomic and the window cannot slide. All four job-creating paths —
      `POST /documents`, `POST /jobs`, `POST /exports` and the socket's `start` — call
      `consume_usage_quota`; an unavailable counter raises `quota_exceeded`, because an uncounted
      quota is an unlimited one.)*
- [x] Job creation: PostgreSQL row first, then RabbitMQ publish; references only, never content.
      Publisher confirms belong to the adapter behind the port. *(`AmqpPublisher`: confirms,
      `DeliveryMode.PERSISTENT`, durable topic exchange, three attempts then the row is flagged
      with `mark_publish_failed` and the request fails. `publish=False` records the row and stops,
      which is how a quarantined document's OCR job stays off the bus.)*
- [x] Back-pressure: `429` with `Retry-After` when queue depth exceeds the operational threshold.
      *(the depth is a real passive queue declare, read per request; a probe failure reports a
      depth over the threshold, so an unobservable broker refuses new work.)*
- [x] Mandatory antivirus with no "scan skipped" path. *(`ClamdScanner` over clamd's
      `zINSTREAM`/`zSCAN`; `scan_upload` returns `UNAVAILABLE` for an absent, unreachable, slow or
      unparseable scanner, and the gate turns that into quarantine plus an operational alert.)*
- [x] `/internal/v1` for the worker callbacks, on its own peer network and service allowlist, with
      the overlap against the proxy network refused at startup.
- [x] Bound web workers (`API_WEB_CONCURRENCY`, `API_WORKER_MAX_REQUESTS`) and a reduced
      PostgreSQL pool (`API_DB_POOL_SIZE`, `API_DB_MAX_OVERFLOW`), asserted together at startup.
- [x] Error envelope `{code, message, retryable, correlation_id, details?}` with no leaked
      internals; codes asserted against `packages/contracts/schemas/common/error.json`.
- [x] The real publisher, the real broker probe, the real Redis fan-out and the real quota counter.
- [ ] `openapi/v1.json` generated in CI.
- [ ] PostgreSQL repositories for documents, jobs, the event journal and idempotency. **Blocked on
      migrations, not on code**: see the "Why four stores are still provisional" block in
      `app/composition.py` and the request list in the wave scratchpad. `wire()` flags each adapter
      individually and `provisional_adapters_in_production` names the ones still outstanding, so
      this box ticks itself one adapter at a time.

### P1
- [ ] Mount `app/llm` behind tenant provider activation; cost and token metrics per run.
- [ ] Run-scoped WebSocket authorization and AG-UI event contract.

### P2
- [ ] `POST /api/v1/qa` wired to the retrieval service with ACL pre-filter and post-filter.

### P3
- [ ] Measure and document extraction of `realtime` into its own unit.

## 5. Rules & constraints

- Identity headers are trusted only from the proxy network; everything else is a spoofing attempt
  and is logged as such. `/internal/v1` has its *own* network and its own per-surface service
  allowlist, and the two networks may not overlap.
- A derived artefact is re-authorised against what it was derived from, at the moment it is
  fetched. An export's manifest records its source versions; `GET /exports/{id}` puts every one
  of them back through the document read path before opening a byte, because an artefact in the
  store proves it was allowed to be made and proves nothing about now — a source frozen under
  art. 18 or erased since must refuse the artefact too.
- Fail closed, concretely: no scanner → `UNAVAILABLE` → quarantine + operational alert; no legal
  basis in the register → quarantine; an unreadable quota counter → `quota_exceeded`; an
  unreadable queue → over the back-pressure threshold; an unreadable restriction register →
  `restriction_unavailable`, not an unrestricted read; an unmapped worker status → failure.
- Production refuses to start while any adapter is provisional, and the refusal names them.
- Operational limits, all defined rather than implied: publish = 3 attempts / 5 s each; antivirus
  = `AV_SCANNER_TIMEOUT_SECONDS` (default 20 s, capped at 120); quota count = 2 s; upload body =
  `DOCUMENTS_MAX_FILE_BYTES`, read in 256 KiB chunks; SSE connection = 900 s then the client
  resumes from `last_sequence`; resume window = 500 events.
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

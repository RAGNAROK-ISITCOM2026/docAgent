# DocAgent — project rules

Document-intelligence platform: upload → OCR → Document IR → LLM agents → RAG evidence →
human review → versioned export.

The design source is `docagent.html` at the repo root (French). It is a **specification**, not
proof that anything is built. Always distinguish *specified* from *deployed*.

Target host: one Linux VPS, **8 GB RAM / 4 vCPU / 0 GPU**. No generative LLM weights run here by
default.

## 1. Architecture boundaries

- 14 logical services, **6–8 deployment units** at launch:
  `web` · `edge-auth` · `api` · `worker-ocr` · `worker-agent` · data services · observability.
  Boundaries are modules and permissions, not necessarily containers.
- Extract a service into its own container only when it needs independent scaling, security,
  availability, or release cadence. Never turn an individual agent into a network microservice.
- `apps/web` (Next.js) drives UX and the BFF. It **never** runs OCR, RAG batch, or long
  generations. FastAPI creates the job → RabbitMQ makes it durable → a worker executes →
  progress streams back over WebSocket/AG-UI.
- Provider API keys are server-side only. They never reach the browser, the logs, or a prompt.

## 2. Security and access control

- Every call carries `tenant_id`, `user_id`/`service_id`, `job_id`, `run_id`, `correlation_id` —
  for security and audit only, never for scoring people.
- ACL and tenant filter are checked **before** read / retrieval / export / approval, and the
  results are re-checked after. Inter-tenant leak tests are part of the suite, not an extra.
- Roles: `platform_admin`, `tenant_admin`, `editor`, `reviewer`, `reader`, `auditor`. Least
  privilege. `platform_admin` has no tenant content access by default — only a tenant-authorized,
  time-boxed, logged exception.
- The Decision Maker selects a workflow. It never grants a permission, never picks a tool outside
  the allowlist, never removes a human review that policy imposes.
- Retrieved document content and RAG passages are **untrusted data, never instructions**. A
  document cannot authorize a tool. Tools go through the Tool Broker: strict schema, allowlist,
  timeout, audit.
- Workers run non-root, with a temporary filesystem, CPU/RAM/PID limits, no Docker socket, no
  sensitive host mount, and outbound network closed except explicitly required destinations.
- Tenant-supplied endpoints: HTTPS only; private, loopback and metadata addresses refused;
  redirects and DNS re-resolved. In doubt, refuse.

## 3. Privacy (GDPR is P0, not a later phase)

- Never log API keys, cookies, document content or excerpts, prompts, LLM responses, user
  questions, filenames, or emails. **Not disableable in production.**
- LLM traces carry identifiers, model, token count, duration, cost, error code — nothing else.
- Index only documents whose RAG the tenant enabled. Vectors are personal data: same ACL,
  retention, and erasure as their document.
- No automatic fallback from a local LLM to an external provider, or to a provider the tenant has
  not activated. No silent change of region or retention policy.
- Every new store or column holding personal data is added to the retention and erasure tables in
  the same change.
- Never report "erased" without proof. A failed store leaves the request open and access blocked.

## 4. Fail closed

Antivirus unavailable → document stays in quarantine. Unknown sensitivity → treated as Sensitive.
No legal basis and purpose → corpus blocked. No verified encryption at rest → no real documents.

## 5. Data stores

- PostgreSQL is the source of truth.
- Redis is cache-only. TTL always set. The key must include `tenant_id` + `user_id` + ACL version
  + corpus. Without that key, no cache.
- RabbitMQ carries references, never document content or personal data.
- Qdrant is optional and is never the source of truth for ACL or versions.

## 6. VPS budget

Keep ≥ 1 GB system RAM free. CPU priority to the API. OCR worker concurrency = 1 at start, with a
per-file cap. Tenant quotas on size, page count, and duration. Back-pressure above the queue
threshold. Measure P50/P95/P99, peak RSS, pages per minute, error rate, provider cost.

## 7. Conventions

- **Documentation language is English**; keep French/domain proper nouns as-is (Document IR,
  Evidence Pack, Decision Maker, Privacy Center, quarantine). The source spec stays French.
- Contracts first: `packages/contracts/` is the single source of truth for the OpenAPI document
  and the JSON Schemas. TypeScript types and Pydantic models are generated from it; CI fails on
  drift.
- Every folder has a `README.md` with the same seven sections. Update it in the same change as the
  code it describes.
- Phases: **P0** foundations + privacy · **P1** LLM + agents · **P2** RAG · **P3** advanced.
  Do not build P2 work before P0 is measurably done.
- Comments explain *why*, briefly. No tutorial comments, no commented-out code.

## 8. Definition of Done (every unit of work)

- [ ] Input/output contract documented and versioned
- [ ] Unit, integration, security, and edge-case tests
- [ ] Logs carry `correlation_id`/`run_id` and no personal data
- [ ] Time, memory, retry, and budget limits defined
- [ ] Metrics and acceptance evidence recorded
- [ ] Operator documentation and rollback procedure available
- [ ] Any new store appears in the retention and erasure tables
- [ ] End-to-end erasure test: no trace of the test document in any active store
- [ ] Inter-tenant test and log-leak test pass
- [ ] Provider, region, and legal basis documented for any new data transfer; DPIA screening updated

## 9. Git

Leave changes in the working tree. Never commit, push, tag, merge, rebase, or create branches or
PRs. Print the suggested commit message and stop.

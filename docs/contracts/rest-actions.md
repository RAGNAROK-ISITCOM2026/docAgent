# REST/SSE actions — spec 12 action table, with permission, operation and failure modes

> Deployment unit: api (behind edge-auth)
> Spec sections: 08A, 12
> Phase: P0

**Status: specified.** Every operation below exists in
[`../../packages/contracts/openapi/api-v1.yaml`](../../packages/contracts/openapi/api-v1.yaml) or
in `../../services/api/`, and the permissions are read out of
`../../services/api/app/policy/permissions.py`. None of it is evidence that anything is deployed.

This document is the review surface for the OpenAPI document. Section 2 is the spec 12 action
table from [`README.md`](README.md) section 3, with four columns added: the permission actually
required, the operation that serves it, the failure modes a client must handle, and whether it
exists. Section 4 lists the actions with no operation, which is the part a register must not hide.

## 1. Rules that apply to every row

- Identity arrives as proxy-set forwarded headers, accepted only from `TRUSTED_PROXY_CIDRS`. A
  client-supplied `Remote-*` header is stripped at the edge. The `forwardedIdentity` security
  scheme is not a bearer credential.
- Every call carries `tenant_id`, `user_id`/`service_id`, `job_id`, `run_id`, `correlation_id` —
  for security and audit only, never to score a person.
- The tenant filter and the ACL are checked **before** the read and re-checked on the result.
- **A document the caller may not read answers `404`, never `403`.** `api-v1.yaml` states the
  reason on `GET /documents/{document_id}`: a `403` would confirm the id exists across a tenant
  boundary, which is the leak itself. `services/api/app/documents/service.py` applies the same
  rule to the versions list.
- Errors use the single envelope in
  [`../../packages/contracts/schemas/common/error.json`](../../packages/contracts/schemas/common/error.json):
  stable `code`, client-safe `message`, `retryable`, `correlation_id`. See
  [`error-model.md`](error-model.md).
- No response body, error detail or log line carries document content, an excerpt, a prompt, an
  LLM response, a filename or an email.

## 2. The spec 12 action table, mapped

| Action | Responsibility | Expected result | Permission required | Operation | Principal failure modes | Exists |
| --- | --- | --- | --- | --- | --- | --- |
| Create / complete an upload | FastAPI + storage adapter | Document ID, object ref, validation report | `document:upload` (`editor`, `tenant_admin`) | `POST /documents` → `202` `DocumentAccepted` | `413 payload_too_large`, `415 unsupported_media_type`, `429 quota_exceeded`, `503 antivirus_unavailable` — the document stays quarantined | yes |
| Read documents the caller may read | Document and tenant ACL | A page of documents | `document:list` (`reader` and above) | `GET /documents` → `200` `DocumentPage` | `403 authorization_denied` | yes |
| Read one document | Document and tenant ACL | Metadata, state, sensitivity, `rag_enabled` | `document:read` | `GET /documents/{document_id}` → `200` `Document` | `404` for unknown **and** for unreadable | yes |
| List versions | Document and tenant ACL | Versions, newest first | `document:read` (see section 3) | `GET /documents/{document_id}/versions` → `200` | `404` same rule | yes |
| Create a processing run | FastAPI + RabbitMQ + LangGraph | Run ID, job status, execution plan | `job:create` (`editor`, `tenant_admin`) | `POST /jobs` → `202` `Job` | `429 back_pressure_active` above `QUEUE_BACKPRESSURE_THRESHOLD` — the job is refused, never silently queued | yes |
| Read job state | FastAPI | Job state, attempt, error | `job:read` | `GET /jobs`, `GET /jobs/{job_id}` | `404` | yes |
| Read run state | FastAPI | State, `review_required`, `tool_calls_used` | `run:read` | `GET /runs/{run_id}` → `200` `Run` | `404` | yes |
| Read SSE events | FastAPI / BFF | Progress, step states, errors, completion | `run:subscribe` | `GET /runs/{run_id}/events?last_sequence=N` → `text/event-stream` | Connection drop; the client resumes from its last applied sequence. See [`sse-and-agui-events.md`](sse-and-agui-events.md) | yes |
| Accept / reject | `reviewer` or `editor` permission | Audited decision and updated version | `run:review` **and** role `reviewer` or `tenant_admin`, plus the run ACL re-checked at approval | `POST /runs/{run_id}/review` → `200` `Run` | `403` wrong role or ACL, `409` run not awaiting review | yes |
| Read findings / suggestions | Document and tenant ACL | Evidence, severity, diff, status | — | **none** | — | **no** — see section 4 |
| Read the report with citations | Exporter / renderer | Sections, status, citations | `report:read` | `GET /reports/{run_id}` → `200` `Report` | `404`. A section with no evidence returns `status: unsupported` and an i18n `body_key` — the gap is a finding, never filled with prose | yes |
| Create an export | Exporter, after validation | Artifact ref and short-lived, user-bound, revocable link | `export:create` (`editor`, `tenant_admin`) | `POST /exports` → `202` `Job` | `403`, `409` result not reviewed | yes |
| Delete a document | `tenant_admin` or owner + Privacy Service | Erasure job ID, access blocked immediately, per-store status | `document:delete` (`tenant_admin` only) | **none** — reachable only as a rights request of `scope: document` | — | **partial** |
| Handle a person's erasure request | `tenant_admin` + Privacy Service | Document search, human review, erasure, report | `privacy:request:open` | `POST /privacy/rights-requests` with `kind: erasure` → `202` | Stays `open` until every store reports done **with proof**; an unverifiable store keeps `access_blocked: true` | yes |
| Configure the tenant legal-basis register | Tenant controller + Privacy Service | Immutable art. 6 basis and permitted-purpose codes for one document type/reference | `acl:admin` and role `tenant_admin` | `GET/PUT/DELETE /privacy/legal-basis/{document_type}/{basis_ref}` | `403` not tenant admin, `404` absent or out-of-tenant entry, `409` conflicting immutable registration; legal validity remains tenant sign-off | yes |
| Delete an account / a tenant | user or `tenant_admin` / `platform_admin` + Privacy Service | Sessions revoked, data deleted or pseudonymised, report | — | **none** | — | **no** |
| Export a person's data | user or `tenant_admin` + Privacy Service | JSON/CSV archive and files, temporary link | `privacy:request:open` | `POST /privacy/rights-requests` with `kind: portability` → `202`; **no artifact-delivery operation** | — | **partial** |
| Rectify a value | `editor` permission + validation | New version; wrong value removed from use and from the index | `document:rectify` (`editor`, `tenant_admin`) — defined, never called | **none**; expressible only as `kind: rectification` | — | **partial** |
| Restrict or object to processing | `tenant_admin` + Privacy Service | Document frozen: no LLM, no RAG, no export | `privacy:request:open` | `POST /privacy/rights-requests` with `kind: restriction` or `objection` | `FROZEN_DOCUMENT_FORBIDDEN` refuses `qa:ask`, `export:create`, `job:create`, `document:rectify` on a frozen document whatever the role | yes |
| Track a rights request | `tenant_admin` permission | Status, deadline, decision, evidence | `privacy:request:read` (`tenant_admin`, `auditor`) | `GET /privacy/rights-requests`, `GET /privacy/rights-requests/{request_id}` | `404`. The per-store checklist is `StoreErasureState`; `proof_count` other than `0` is a failure | yes |

## 3. Notes a consumer must not guess

- **`version:list` is granted but never demanded.** The action exists in `permissions.py`, is
  granted to `reader` and above, and is recognised by the document ACL check in `policy/acl.py`.
  No route calls `require_permission` with it: `service.list_versions` calls `read_document`
  first, so the versions operation is gated by `document:read`. A client must not assume holding
  `version:list` alone is enough.
- **`platform_admin` holds exactly one action**, `platform:operate`, and none of
  `CONTENT_ACTIONS`. There is no operation by which it reads tenant content. The break-glass
  exception is tenant-authorised, time-boxed and logged — see `../../services/api/app/policy/`.
- **`JobRequest.subject`** carries the user's own question (max 2000 characters). It is personal
  data: stored, never logged, and never composed from retrieved document text.
- **`ReviewDecision.reason_key`** is an i18n key (`^[a-z0-9.]+$`), not free text, so a refusal
  cannot echo content. `note` is stored and never logged.
- **Export links.** `ExportRequest` yields a `Job`; the artifact is described by
  `export-manifest.json`, whose `download` block describes a short-lived, user-bound, revocable
  reference only. There is no field for a durable or shareable URL.
- **Health endpoints** (`GET /healthz`, `GET /readyz`) carry `security: []`. `/healthz` touches no
  dependency on purpose, so a dependency blip never restarts the API plane.

## 4. Gaps — spec 12 actions and implemented operations that do not line up

**Spec 12 actions with no operation at all:**

1. **Read findings / suggestions.** `../../packages/contracts/schemas/finding.json` is written and
   generates both artefacts, and `auditor.out.json` returns an array of findings. No operation
   returns one, and no operation accepts an accept/reject decision *on a finding* — the only
   decision surface is `POST /runs/{run_id}/review`, which decides a run. `finding.json` is
   therefore published and unconsumed, and the spec 12 row "Accept / reject → audited decision and
   updated version" is served only at run granularity.
2. **Delete an account / a tenant.** No operation, no permission action. `RightsRequest.scope`
   offers `document`, `subject` and `corpus`; none of the three is a tenant.
3. **Delivery of a portability archive.** `kind: portability` can be opened and tracked, but no
   operation returns the JSON/CSV archive or its temporary link.
4. **Rectification as an operation.** `document:rectify` is defined and granted; nothing calls it.
   A rectification can only be *requested*, not performed.

**Implemented operations absent from the OpenAPI document** — the Definition of Done in
[`README.md`](README.md) section 6 requires none to exist:

| Operation | Source | Permission |
| --- | --- | --- |
| `GET /admin/models` | `../../services/api/app/llm/router.py` | role `tenant_admin` + `provider:admin` |
| `PUT /admin/providers/{provider_id}` | same | same |
| `DELETE /admin/providers/{provider_id}` | same | same |
| `WS /ws` | `../../services/api/app/realtime/ws_router.py` | `run:subscribe`, per run |

**Permission actions with no operation:** `document:rectify`, `document:delete`, `qa:ask`,
`quota:admin`, `audit:read`, `platform:operate`. Each is enforceable and unreachable.

## 5. Related

- [`contract-register.md`](contract-register.md) — the index and the full gap list
- [`error-model.md`](error-model.md) — codes, retryability, what a client may show a user
- [`sse-and-agui-events.md`](sse-and-agui-events.md) — the event stream this table's SSE row serves
- [`versioning-and-deprecation.md`](versioning-and-deprecation.md) — how `/api/v1` may change
- [`../../services/api/`](../../services/api/) — the implementation
- [`../compliance/`](../compliance/) — legal basis and retention of what these actions carry
- [`../architecture/README.md`](../architecture/README.md) — the flows these actions serve

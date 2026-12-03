# 06 — Inter-service rules

> Spec sections: 02, 02A, 08, 12
> Status: **specified and implemented on each side separately; the two sides do not agree.**
> The identity contract below is a **deployment blocker**.
> Phase: P0

## Which transport, and when

| Transport | Used for | Never used for |
|---|---|---|
| REST (`/api/v1`) | Synchronous reads, document and job creation, review decisions, provider activation | Long work. An endpoint that would block on OCR or a generation is a design error. |
| RabbitMQ | Durable handoff to a worker | Document content, excerpts, or any personal data — **references only** |
| SSE / WebSocket | Run progress and AG-UI events to the client | Commands. The event stream is one-directional output. |
| Direct in-process call | Agent nodes inside the orchestrator | Turning an individual agent into a network microservice |

Next.js drives UX and the BFF. FastAPI creates the job → RabbitMQ makes it durable → a worker
executes → events stream back.

## Mandatory correlation fields

Every call, on every transport, carries all five:

`tenant_id` · `user_id` **or** `service_id` (exactly one) · `job_id` · `run_id` · `correlation_id`

They exist for security and audit only. Using them to score, rank, or profile a person is
forbidden; per-person metrics are forbidden, aggregates only.

## ACL ordering

The tenant filter and ACL are evaluated **before** every read, retrieval, export and approval, and
the returned results are **re-checked after**. A stale ACL snapshot denies rather than gambling
that the change was a widening (`app/policy/acl.py` step 4). Inter-tenant leak tests are part of
the suite, not an extra.

## Tool Broker

Every tool call from an agent passes the broker: strict schema, allowlist, timeout, audit. A
document cannot authorize a tool. Retrieved content and RAG passages are data, never instructions.

## Identity propagation — the contract that should hold

The edge is the only ingress. It deletes every `Remote-*` header arriving from a client, runs
forward-auth, then sets the trusted set from the forward-auth **response**. The API believes those
headers only from a trusted peer address.

| Header | Set by | Read by the API as | Required |
|---|---|---|---|
| `Remote-Tenant` | edge | `tenant_id` | **yes — refuses without it** |
| `Remote-User` | edge | `user_id` | exactly one of user / service |
| `Remote-Service` | edge | `service_id` | exactly one of user / service |
| `Remote-Groups` | edge | authorization input, never a decision | no |
| `Remote-Email-Hash` | edge | pseudonymous identifier | no |
| `Remote-ACL-Version` | edge | `acl_version` | **yes in practice — see defect 2** |
| `X-Correlation-Id` | edge | `correlation_id`, unchanged across every hop | **yes** |

## ⚠️ The contract is broken end to end

The two sides disagree today. Three compounding defects, each verified in source:

**Defect 1 — `Remote-Tenant` is never forwarded, and the API fails closed without it.**
`services/api/app/core/identity.py:112-119` reads `remote-tenant` and raises
`IdentityNotTrusted(reason_code="bad_tenant")` when it is missing or malformed. The edge copies
only `Remote-User Remote-Groups Remote-Email-Hash` — `apps/edge-auth/caddy/snippets/identity.caddy:101`
(browser) and `:121` (API), matching the allowlist table in
`apps/edge-auth/policy/header-allowlist.md:15-18`, which does not list a tenant header at all.
**As configured, every authenticated request is refused.**

**Defect 2 — `Remote-ACL-Version` is never forwarded either.** `identity.py:115` therefore
defaults `acl_version` to `"0"`. Combined with `app/policy/acl.py:90` — a snapshot that differs
from the record's version denies — every record carrying a real ACL version would be denied even
after defect 1 is fixed. Fixing the tenant header alone turns a total outage into a silent
deny-all.

**Defect 3 — the correlation id does not survive a hop.** The edge **denies**
`X-Correlation-Id` (`header-allowlist.md:33`, prefix and explicit deny list) and sets
`X-Request-Id` instead. The API never reads `X-Request-Id`: `core/middleware.py:63-66` reads
`HEADER_CORRELATION = "x-correlation-id"` and falls back to `new_correlation_id()` when absent. So
`correlation_id` is regenerated on every hop, breaking the end-to-end audit trail that the project
rules require on every call.

### What this needs

One ADR deciding which side moves — the edge forwards `Remote-Tenant`, `Remote-ACL-Version` and a
correlation header the API reads, **or** the API's contract changes to the edge's vocabulary — then
a fix on that one side, and an integration test that drives a real request through the edge into
the API and asserts tenant, ACL version and a stable `correlation_id`. No such test exists.

Do not fix one defect in isolation: defects 1 and 2 must land together, or the result is a
deny-all that looks like a working deployment.

## Related

- [`08-trust-boundaries.md`](08-trust-boundaries.md) — why the edge strips, and the untrusted zones
- [`07-request-job-run-sequence.md`](07-request-job-run-sequence.md) steps 1–2
- [`../adr/README.md`](../adr/README.md) — where the deciding ADR belongs
- [`../contracts/README.md`](../contracts/README.md) · [`../compliance/README.md`](../compliance/README.md)

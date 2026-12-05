# policy — API & Policy Service: the authorization core of DocAgent

> Deployment unit: api
> Spec sections: 02A, 08, 08A, 11, 12
> Phase: P0

## 1. Responsibility

`policy` is the single decision point for "may this identity perform this action on this object in
this tenant?". It turns the identity forwarded by `edge-auth` into a role set, resolves document
and corpus ACLs, enforces tenant isolation, and applies quota and budget policy. No other module
decides access: `documents`, `privacy`, `realtime`, `llm` and the workers all call into `policy`
and obey its answer. A denial is a logged security event, never a silent empty result.

**Owns**
- Role model, permission matrix and the role → permission resolution.
- Document, version and corpus ACL evaluation, before and after retrieval.
- Tenant isolation enforcement and the inter-tenant leak test suite.
- Quota and budget policy objects (per tenant, per user, per run).
- The time-boxed, logged break-glass exception for `platform_admin`.

**Does not own**
- Authentication, sessions, MFA enforcement — `../../../../apps/edge-auth`.
- Document metadata and version storage — `../documents`.
- Data-subject rights workflows — `../privacy`.
- Workflow selection — `../../../worker-agent/orchestrator` (Decision Maker).
- Audit log storage schema — `../../../../db/migrations` (written through `../core`).

## 2. Planned structure

```
policy/
  __init__.py
  roles.py                 # role enum, hierarchy-free least-privilege definitions
  permissions.py           # action enum + role -> action matrix, single source
  acl.py                   # document/version/corpus ACL resolution and the ACL version check
  acl_versions.py          # the ACL version registry: monotonic bump + cache invalidation
  tenant.py                # tenant scoping helpers; every query must be scoped
  decisions.py             # allow/deny result object with reason code for audit
  dependencies.py          # FastAPI dependencies: require_permission, require_document_access
  postfilter.py            # re-check of assembled results before they leave the process
  quotas.py                # per-tenant/per-user quota and budget policy (the predicate)
  usage.py                 # the quota usage counter: window, port, fail-closed on outage
  breakglass.py            # time-boxed platform_admin exception, tenant-authorized, logged
  audit.py                 # authorization audit events (decision, reason, correlation_id)
  router.py                # /api/v1/admin/roles, /acl, /quotas (tenant_admin only)
  tests/
    test_matrix.py         # every (role, action) pair asserted explicitly
    test_tenant_isolation.py  # inter-tenant leak tests, read/retrieval/export/approval
    test_breakglass.py     # expiry, revocation, audit completeness
```

## 3. Interfaces & contracts

**Inbound**
- In-process: `require_permission(action)`, `require_document_access(document_id, action)`,
  `check_corpus_access(corpus_id)`, `postfilter(results)`, `consume_quota(kind, amount)`.
- REST (tenant_admin, MFA): `GET/PUT /api/v1/admin/roles`,
  `GET/PUT /api/v1/documents/{document_id}/acl`, `GET/PUT /api/v1/admin/quotas`.

**Outbound**
- PostgreSQL: `tenants`, `users`, `role_assignments`, `document_acl`, `corpus_acl`,
  `acl_versions`, `quota_counters`, `authorization_audit`, `breakglass_grants`.
- Redis: quota and rate-limit counters only, TTL mandatory, key includes `tenant_id`.

**Events**
- Emits `authz.denied`, `authz.breakglass.granted`, `authz.breakglass.expired`,
  `acl.changed` (which bumps the ACL version and invalidates dependent Redis keys).

The ACL version is a **server-side** value. `../core/identity.py` reads `Remote-Acl-Version` off
the forwarded headers, but that is the caller's *claim*: `acl_versions.AclVersionRegistry` holds
the fact, and a claim that differs from it denies in both directions — an older claim is never
read as "the change was probably a widening", a newer one is never read as a permission. The
registry's bump is monotonic, stores before it invalidates (the other order lets a read repopulate
the cache under the old version), and raises rather than reporting a cache it could not prove
emptied. `acl_versions` holds `(tenant_id, version, changed_at)` only: no personal data, so it
carries no retention clock of its own and disappears with its tenant.

A decision object, for illustration only:

```
{ "allow": false,                  # never "maybe"
  "reason_code": "acl_denied",     # stable code for audit and metrics
  "tenant_id": "...",              # scope the decision was evaluated in
  "acl_version": 42 }              # value that must match the cache key
```

## 4. Implementation plan

> **Status (this change)** — implemented: `permissions.py` (role -> action matrix as data),
> `acl.py` now also exposes `with_privacy_flags`, the setter that `AclRecord.access_blocked` and
> `.frozen` never had: `privacy.rights.restriction_effects` derives the two flags from an object's
> open rights requests and the overlay stamps them on before `evaluate` runs. It is **monotonic** —
> it only ever adds a restriction — so two independent sources of a denial cannot cancel out.
> `composition.py` now applies it to shared SQL document `get`/`list` records and run-access
> records before evaluation and result re-checks. Register lookup failure refuses the ACL check;
> the overlay never broadens access. Focused proof: `tests/unit/test_privacy_restriction_acl.py`
> (17 tests, including both open erasure/restriction, an unaffected document, postfilter denial,
> and an unavailable-register refusal). **Deployment limitation:** the rights repository remains
> provisional and in-memory, so this wiring does not establish durable or deployed enforcement.
>
> `acl.py` (the canonical predicate plus `postfilter`), `acl_versions.py` (the per-tenant ACL
> version registry behind an `AclVersionStore` port, with the bump, the cache invalidation and the
> server-side freshness check), `tenant.py` (structural scoping, now also asserted statically by
> `../../../../scripts/ci-verify-tenant-scoping.sh`), `decisions.py`, `quotas.py`,
> `backpressure.py`, `breakglass.py`, `audit.py`, `service.py`.
> Not yet: `router.py` for the admin surface, and the PostgreSQL adapter behind `AclVersionStore`
> (no `db.py` exists yet; the port has a fake in `tests/unit/test_acl_versions.py`).

### P0
- [x] Define roles `platform_admin`, `tenant_admin`, `editor`, `reviewer`, `reader`, `auditor`
      with no implicit inheritance; every grant is explicit.
- [x] Build the role → action matrix as data, assert every pair in a table-driven test.
- [x] `platform_admin` gets zero tenant content permissions by default; only platform operations.
- [x] Implement break-glass: tenant-authorized, scoped to named documents, hard expiry
      (`POLICY_BREAKGLASS_MAX_TTL`), auto-revoked, every use written to `authorization_audit`.
- [x] Make tenant scoping structural: a repository call without a tenant scope raises at runtime
      and fails a static check in CI.
- [x] Enforce ACL **before** read, retrieval, export and approval via FastAPI dependencies.
- [x] Enforce ACL **again** in `postfilter` on assembled results (lists, evidence packs, exports);
      drop and log anything that no longer passes.
- [x] Maintain `acl_versions`; bump on any ACL change and invalidate Redis keys carrying the old
      version.
- [x] Quotas: documents/day, pages/day, max file size, max pages, max run duration, max LLM tokens
      and cost per tenant per period; `429` with `Retry-After` on exhaustion.
      *Scope of this tick (re-measured 2026-12-03):* the predicate, the policy table and the `429` +
      `Retry-After` envelope are implemented and tested (`quotas.py`, `factory.py:62`,
      `test_quotas_backpressure.py`), and the per-file caps genuinely bind because they read real
      byte and page counts. The **counter** that the per-period quotas were missing now exists —
      `usage.py`, proved by `test_quota_usage_counter.py` (12 tests): a fixed window in the key so
      expiry is structural, increment-then-roll-back so two concurrent requests cannot both spend
      the last unit, a tenant-scoped key with no `user_id` in it, a `MAX_RESERVATION` ceiling, and
      **fail closed** — an unavailable counter raises `quota_exceeded` with
      `reason_code=usage_counter_unavailable`, because an uncounted quota is an unlimited one.
      **What is still open:** `jobs/router.py:74,156` still pass `used=0`, and no Redis adapter
      implements `UsageCounterPort` (`InMemoryUsageCounter` is provisional and single-process).
      Those two call sites belong to `../jobs`/`../core`; until they change, **no daily quota
      binds in a deployed system**, whatever the policy table says.
- [x] Inter-tenant leak test suite: for each of read, search, retrieval, export, approval and
      events, assert tenant B cannot reach tenant A's object by id, by filter, or by error message.
- [x] Re-authorize at approval time, not at suggestion time.

### P1
- [x] Budget policy consumed by `../llm` (per-tenant token/cost caps, hard stop not degrade).
- [x] Mandatory-human-review flags that the Decision Maker cannot remove.

### P2
- [x] Corpus-level ACL used as the Qdrant pre-filter and re-checked on returned chunks.

## 5. Rules & constraints

- Least privilege: a role gets the minimum set of actions needed; new actions default to denied.
- `platform_admin` has **no** access to tenant content by default. Access requires an explicit,
  tenant-granted, time-boxed and fully logged exception; expiry is enforced server-side.
- ACL and tenant filter are checked before read/retrieval/export/approval **and** re-checked after
  results are assembled. One check is not enough.
- The Decision Maker selects a workflow; it never grants a permission, never picks a tool outside
  the allowlist, and can never remove a human review imposed by policy.
- `auditor` may read nominative security journals; that read is itself logged. Aggregated metrics
  only elsewhere, with a minimum-population threshold — never per-person employee scoring.
- Denials log a reason code, `tenant_id` (pseudonymised user id) and `correlation_id` — never the
  object content, filename or email.
- Caching an authorization result is only allowed with a key containing
  `tenant_id + user_id + ACL version + corpus` and a TTL.

### Extraction path

Extracting `policy` into its own container would mean: exposing the decision API over a private
network with mTLS and a service identity; accepting one network hop on every read (the dominant
cost, since `postfilter` runs per result page); replicating the ACL version counter or accepting a
cache-invalidation race; and giving the standalone service its own read-only PostgreSQL role. It is
only worth it if an external consumer needs the same decisions, or if authorization must scale
separately from the API. Until then the in-process module boundary plus a separate DB role gives
the same isolation at no latency cost.

## 6. Definition of Done

- [ ] Permission matrix documented and versioned in `../../../../packages/contracts`.
- [ ] Unit tests over every `(role, action)` pair; integration tests on real DB rows; security
      tests for inter-tenant leaks and break-glass expiry; edge tests for deleted/frozen documents.
- [ ] Authorization audit lines carry `correlation_id`, reason code and no personal data.
- [ ] Break-glass TTL, quota windows and `429` behaviour configured and measured.
- [ ] Metrics: deny rate by reason code, quota rejections, break-glass grants active.
- [ ] Operator doc for granting/revoking break-glass and rollback of an ACL change.
- [ ] `document_acl`, `corpus_acl`, `authorization_audit`, `breakglass_grants` present in the
      retention (audit 12 months) and erasure tables of `../privacy`.

## 7. Related

- [`../documents/`](../documents/README.md), [`../privacy/`](../privacy/README.md),
  [`../realtime/`](../realtime/README.md), [`../llm/`](../llm/README.md),
  [`../core/`](../core/README.md)
- [`../../../worker-agent/orchestrator`](../../../worker-agent/orchestrator) — Decision Maker.
- Spec: 08 (security, identity, authorization), 08A-I (user activity), 02A (governance rules),
  12 (per-action permissions).

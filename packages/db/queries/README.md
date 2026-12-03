# db/queries — the read contract: one predicate, one pool

> Deployment unit: data (consumed by `api` and the workers)
> Spec sections: 08, 09, 11
> Phase: P0

## 1. Responsibility

Two normative documents: the predicate every read must carry, and the connection budget every
process must respect. Both exist because the failure they prevent is systemic — a forgotten
tenant filter is a cross-tenant disclosure, and an unbounded pool is a 1 GB budget overrun that
takes the API down with it.

**Owns**
- The canonical tenant + ACL predicate, the role matrix, the result re-check, the cache-key rule
  (`acl.md`).
- Pool sizes, timeouts, pooler mode, role separation and the metrics that police them
  (`pool.md`).

**Does not own**
- Table shape and indexes — `db/schema/`.
- The code that implements the predicate — `services/api/`.
- Container limits — `infra/compose/`.

## 2. Planned structure

```
db/queries/
  README.md   # this file
  acl.md      # the canonical predicate, role matrix, re-check, cache keys
  pool.md     # pool arithmetic, timeouts, pooler mode, roles, metrics
```

## 3. Interfaces & contracts

**Inbound** — the verified identity context: `tenant_id`, `user_id`/`service_id`, roles,
`correlation_id`. Never a tenant id taken from a request body, a query parameter, or a header
trusted outside the proxy network.

**Outbound** — `SET LOCAL docagent.tenant_id` as the first statement of every transaction, then
the predicate, then the result re-check. The same binding is what the row-level-security policy
of every table reads, so these documents and the migrations are one mechanism described twice.

**Error contract** — "not found" and "not permitted" return the **same** typed error, so an
identifier cannot be probed for existence. Pool exhaustion returns a typed `503` with
`Retry-After`, never a silent queue.

## 4. Implementation plan

### P0 — done
- [x] `acl.md`: predicate, six load-bearing clauses, role matrix, result re-check, write path,
      cache-key rule, audit obligation.
- [x] `pool.md`: memory arithmetic inside the 1 GB share, 24 connections allocated by consumer,
      the timeout table, pooler-mode rules, metrics and alert thresholds.

### P0 — remaining
- [ ] Assert the predicate in the API's test suite for every read path, not only in review.
- [ ] Record the P50/P95/P99 and pool figures named at the end of `pool.md`.

### P1
- [ ] Extend the role matrix when `findings` and `approvals` land.

## 5. Rules & constraints

- `SET LOCAL`, never `SET`: a plain `SET` leaks a tenant binding into the next request that
  borrows a pooled connection. Statement-mode pooling is forbidden for the same reason.
- The predicate is checked **before** the work and re-checked **on the result**. A mismatch on
  the result is a security incident, logged with `correlation_id` and no personal data — never
  silently filtered out.
- Every read is bounded by a `LIMIT`; every statement is bounded by a `statement_timeout`.
- No cache entry without `tenant_id` + `user_id` + ACL version + corpus in the key, and no key
  without a TTL (maximum one hour).
- `platform_admin` has no tenant content access by default. Access requires a time-boxed,
  reason-coded membership, and every use is in `audit_log`.

## 6. Definition of Done

- [x] Predicate and pool contract documented and versioned.
- [ ] Tests: ACL predicate tests, inter-tenant leak suite, pool-exhaustion behaviour test.
- [x] Logs carry `correlation_id`; no parameter value that could be content is logged.
- [x] Timeouts, pool maximum, retry policy and row limits defined.
- [ ] Metrics and acceptance evidence recorded.
- [x] Operator documentation: the metric and alert table in `pool.md`.

## 7. Related

- [`../schema/tenancy.md`](../schema/tenancy.md) — why the predicate is primary and RLS is the
  backstop · [`../schema/indexes.md`](../schema/indexes.md) — the index behind each predicate
- [`../../services/api/README.md`](../../services/api/README.md) — the plane that applies it
- [`../../infra/README.md`](../../infra/README.md) — the capacity contract

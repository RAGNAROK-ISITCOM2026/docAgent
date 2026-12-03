# db/queries/acl.md — the canonical tenant + ACL predicate every read must carry

> Phase: P0. Normative. A read path that does not apply this predicate does not pass review.
> Companion: [`../schema/tenancy.md`](../schema/tenancy.md) explains why this layer is primary
> and row-level security is the backstop.

## 1. The rule in one sentence

**Bind the tenant to the session, filter by the predicate before the work, and re-check the
predicate on the rows you are about to return — every read, retrieval, export and approval.**

## 2. Step 0 — bind the session (not optional, not cached)

The first statement of every transaction, before any read:

```sql
SET LOCAL docagent.tenant_id = :tenant_id;   -- LOCAL: dies with the transaction
```

`SET LOCAL`, never `SET`: a pooled connection in transaction mode must not carry one tenant's
binding into the next request. If this statement is missing, the row-level-security policy
evaluates to NULL and every tenant-scoped table returns **zero rows** — a visible,
fail-closed bug rather than a silent leak.

`:tenant_id` comes from the verified identity context, never from a request body, a query
parameter, or a header accepted outside the proxy network.

## 3. The predicate

```sql
-- Canonical read of documents. Every document read in the platform starts from this shape.
WITH grants AS (
    SELECT m.role
      FROM memberships m
     WHERE m.tenant_id = :tenant_id
       AND m.user_id   = :user_id
       AND m.revoked_at IS NULL
       AND (m.expires_at IS NULL OR m.expires_at > now())
)
SELECT d.document_id, d.current_version_no, d.sensitivity, d.updated_at
  FROM documents d
 WHERE d.tenant_id = :tenant_id                       -- 1. tenant, always first
   AND d.erased_at IS NULL                            -- 2. erased is not readable
   AND EXISTS (SELECT 1 FROM grants)                  -- 3. a live grant exists
   AND (                                              -- 4. role gate on sensitivity
         EXISTS (SELECT 1 FROM grants WHERE role IN ('tenant_admin', 'editor', 'reviewer'))
         OR d.sensitivity <> 'sensitive'
       )
   AND (                                              -- 5. quarantine gate
         d.is_processable
         OR EXISTS (SELECT 1 FROM grants WHERE role IN ('tenant_admin', 'editor'))
       )
 ORDER BY d.updated_at DESC
 LIMIT :limit;                                        -- 6. always bounded
```

Clause by clause, and why each one is load-bearing:

| # | Clause | Without it |
| --- | --- | --- |
| 1 | `tenant_id = :tenant_id` | cross-tenant disclosure; RLS catches it, but the query is still wrong and the plan is worse |
| 2 | `erased_at IS NULL` | a document reported as erased is still readable — the project's worst privacy regression |
| 3 | a live, unexpired grant | a revoked or expired membership still reads. `platform_admin` has **no** tenant content access unless a time-boxed, reason-coded grant exists |
| 4 | sensitivity gate | a `reader` reads Sensitive documents. RLS cannot express this, which is why this layer is primary |
| 5 | quarantine gate | an unscanned or infected document reaches a user. Unknown sensitivity is Sensitive; unscanned is not readable |
| 6 | `LIMIT` | an unbounded read on a 1 GB budget is a self-inflicted outage |

**Derived reads inherit, never re-derive.** `document_versions`, `document_blocks`, `jobs`,
`runs` and `run_events` are reached by joining the *already authorised* document or job, with
`tenant_id` repeated in the join:

```sql
  FROM document_blocks b
  JOIN authorised_documents d
    ON d.tenant_id = b.tenant_id        -- tenant repeated in the join, never assumed
   AND d.document_id = b.document_id
 WHERE b.tenant_id = :tenant_id
   AND b.version_no = :version_no
```

## 4. Role matrix

| Role | `documents` | Sensitive | `document_blocks` | `jobs` / `runs` | `rights_requests` | `audit_log` | `retention_policies` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `platform_admin` | **none by default** | none | none | none | none | none | none |
| `tenant_admin` | read, write | yes | read | read, write | read, write | read | read, write |
| `editor` | read, write | yes | read | read, create | none | none | none |
| `reviewer` | read, approve | yes | read | read | none | none | none |
| `reader` | read | **no** | read | none | none | none | none |
| `auditor` | metadata only | **no** | **none** | read | read | read | read |

`auditor` is the subtle one: it may read *that* a document exists and everything about who
touched it, and may read no block and no content. `platform_admin`'s empty row is the rule, not
an oversight — access is a time-boxed `memberships` grant with a `reason_code`, and every use
of it lands in `audit_log`.

## 5. The re-check after the read

The project rule is "checked before, re-checked on the result". Before serialising:

```python
# Re-check on the result set, not on the request. A join mistake, a stale cache entry or a
# mid-request ACL change all surface here, and the response fails closed.
for row in rows:
    if row.tenant_id != ctx.tenant_id:
        raise TenantIsolationViolation(
            correlation_id=ctx.correlation_id
        )  # alert, not a filter
    if row.sensitivity == "sensitive" and not ctx.may_read_sensitive:
        raise AccessDenied(code="acl.sensitivity")
```

A mismatch is **not** filtered out quietly: it is a security incident, logged with
`correlation_id`, `tenant_id` and a decision code, and nothing personal.

## 6. Writes and approvals

Writes repeat the predicate in the `WHERE` of the `UPDATE`, and verify the affected row count:

```sql
UPDATE documents
   SET sensitivity = :sensitivity, updated_at = now()
 WHERE tenant_id = :tenant_id
   AND document_id = :document_id
   AND erased_at IS NULL
RETURNING document_id;
```

Zero rows returned means "not found **or** not permitted" — the API answers the same typed
error for both, so an id cannot be probed for existence. An approval additionally requires a
`reviewer` or `tenant_admin` grant and is recorded in `audit_log` with `outcome` and
`decision_code`.

## 7. Cache keys

A cached read result is only as safe as its key. The key **must** contain `tenant_id`,
`user_id`, the ACL version and the corpus; without all four there is no cache:

```
docagent:v1:{tenant_id}:{user_id}:{acl_version}:{corpus}:{query_hash}   TTL <= 3600 s
```

Any membership change bumps `acl_version`, which invalidates by construction rather than by a
sweep. TTL is mandatory. A key built from `document_id` alone is refused by the cache helper.

## 8. Audit

Every authorisation decision is appended to `audit_log`: `action`, `outcome`
(`allow`/`deny`/`error`), `decision_code` on a refusal, the pseudonymised actor, the object
reference and the `correlation_id`. The log line carries no file name, no email, no excerpt,
no query text — and `audit_log`'s own `CHECK` constraints make it structurally impossible to
write one.

## 9. Testing this document

Rows 12–16 of the matrix in [`../schema/tenancy.md`](../schema/tenancy.md) exist to test exactly
the clauses above. Any new read path adds a row there in the same change.

## 10. Related

- [`../schema/tenancy.md`](../schema/tenancy.md) · [`../schema/indexes.md`](../schema/indexes.md)
  (every predicate above has a matching index) · [`pool.md`](pool.md)

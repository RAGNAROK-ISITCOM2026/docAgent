# db/schema/overview.md — domain map and entity relationships

> Phase: P0. Covers revisions `0001_tenancy` … `0006_audit_log`.
> Companion documents: [`tenancy.md`](tenancy.md) (isolation and its test matrix),
> [`indexes.md`](indexes.md) (one index per access path), [`retention.md`](retention.md),
> [`erasure.md`](erasure.md), [`../queries/acl.md`](../queries/acl.md).

## 1. What exists today

Six revisions, sixteen tables. Everything else in `db/README.md` section 3 is **specified, not
deployed** — `findings`, `approvals`, `provider_registry`, the RAG chunk inventory and the
export tables arrive in P1/P2 and are not in the chain yet.

| Revision | Domain | Tables |
| --- | --- | --- |
| `0001_tenancy` | Tenancy and identity | `tenants`, `users`, `memberships` |
| `0002_documents` | Documents and Document IR index | `documents`, `document_versions`, `document_blocks` |
| `0003_jobs_runs` | Execution | `jobs`, `runs`, `run_events` |
| `0004_rights` | Data-subject rights | `rights_requests`, `rights_request_steps`, `erasure_register` |
| `0005_retention` | Retention control plane | `retention_policies`, `retention_purge_runs` |
| `0006_audit_log` | Audit | `audit_log` |

**Naming divergence, deliberate.** `db/README.md` lists `app_users` and `user_roles` as
*indicative* names. The chain uses `users` and `memberships`, which is what the API plane and
the contracts package call them. One name per concept; this document is the reconciliation.

## 2. Relationships

```
tenants ──┬─< users ──< memberships
          │     │
          │     └──(owner, author, creator, subject: composite FK on tenant_id + user_id)
          │
          ├─< documents ──< document_versions ──< document_blocks
          │        │              (PK leads with tenant_id; blocks hold hashes, never text)
          │        └── retention_policy_id ──> retention_policies   (FK added by 0005)
          │
          ├─< jobs ──< runs ──< run_events
          │     └── document_id, version_no (optional, composite FK)
          │
          ├─< rights_requests ──┬─< rights_request_steps
          │                     └─< erasure_register
          │
          ├─< retention_policies ──< retention_purge_runs
          │
          └─< audit_log        (ON DELETE RESTRICT; no FK to users, by design)
```

Every `─<` is a **composite** foreign key carrying `tenant_id`. There is not one single-column
reference to a tenant-scoped parent anywhere in the chain, which is what makes a cross-tenant
child row impossible rather than merely improbable.

## 3. What PostgreSQL holds, and what it refuses to hold

| Kind of data | Where it lives | Why |
| --- | --- | --- |
| Who owns what, which version is current, who approved | PostgreSQL | source of truth |
| Document bytes, rendered pages, Document IR payload, exports | object storage | PostgreSQL keeps a pointer plus a hash |
| Block text | object storage, inside the Document IR payload | a text column here would put content into the source of truth and into every query plan and slow-query log |
| Progress snapshots, read cache, rate limits | Redis, with mandatory TTL | cache only |
| Job delivery | RabbitMQ, references only | durability of the *event*, not of the data |
| Vectors | Qdrant (P2, optional) | never authoritative for ACL or versions |

## 4. The four invariants the schema enforces itself

1. **Fail closed on intake.** `documents.quarantine_state` defaults to `quarantined`,
   `sensitivity` to `sensitive`, `rag_enabled` to `false`, and `is_processable` is a *generated*
   column: clean antivirus verdict **and** a legal basis **and** a purpose, or the document is
   not processable. No caller can assert processability.
2. **No proof, no success.** `rights_request_steps` cannot reach `done`, `retention_purge_runs`
   cannot reach `succeeded`, and `erasure_register.verified` cannot be true unless the recorded
   verification count is 0. "Erased" is a measurement, not a claim.
3. **Codes, never messages.** `error_code`, `detail_code`, `decision_code`, `action`,
   `refusal_code` are all constrained to `^[a-z0-9_.]{1,64}$`, and `run_events.payload_ref` to a
   key shape. There is no free-text column in the execution or audit path, so content cannot be
   smuggled into a journal.
4. **Evidence is immutable.** `run_events` is append-only; `audit_log` refuses every UPDATE and
   refuses a row removal unless the session is a retention purge *and* the row is past its own
   generated `expires_at`. The 12-month duration is enforced by the database, not by the
   sweeper's correctness.

## 5. Identifier conventions

- `uuid` surrogate keys, `gen_random_uuid()` server-side (PostgreSQL 13+, no extension).
- `timestamptz` everywhere, UTC, `now()` as the server default. No naked `timestamp`.
- Hashes are `bytea` with an `octet_length(...) = 32` check — SHA-256 or HMAC-SHA-256, never hex
  text, which would double the storage and invite substring matching.
- Monotonic journals use `bigint GENERATED ALWAYS AS IDENTITY` with a `(tenant_id, id)` primary
  key, so the identity column alone is never a cross-tenant handle.
- Enumerations are `text` + `CHECK`, not PostgreSQL `enum`: adding a value must be a reviewed
  migration, and an `enum` cannot be altered inside a transaction on older servers.

## 6. Capacity sketch (1 GB PostgreSQL budget, `infra/README.md`)

| Table | Row estimate at 10 tenants / 50 k documents | Note |
| --- | --- | --- |
| `document_blocks` | ~15 M (300 blocks × 50 k) | the only table with real growth; P3 partitions it |
| `run_events` | ~5 M, 90-day window | bounded by retention, not by traffic |
| `audit_log` | ~20 M, 12-month window | six indexes, four of them partial to stay small |
| everything else | < 1 M combined | negligible |

`document_blocks` is the table to watch: it is why blocks carry no text and why its indexes are
only two. If growth threatens the budget, the P3 move is partitioning by `tenant_id`, not more
indexes.

## 7. Related

- [`tenancy.md`](tenancy.md) · [`indexes.md`](indexes.md) · [`retention.md`](retention.md) ·
  [`erasure.md`](erasure.md)
- [`../queries/acl.md`](../queries/acl.md) — the predicate every read must carry
- [`../queries/pool.md`](../queries/pool.md) — pool arithmetic
- [`../migrations/README.md`](../migrations/README.md) — the migration gate

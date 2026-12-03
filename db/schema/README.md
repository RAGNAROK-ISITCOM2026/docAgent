# db/schema — the schema's documentation of record

> Deployment unit: data
> Spec sections: 09, 08, 08A
> Phase: P0 (overview, tenancy, indexes, retention, erasure), P1-P2 (agent and RAG domains)

## 1. Responsibility

This folder explains the shape of the database and the two registers that govern personal data
in it. The migrations under `db/migrations/versions/` are the executable truth; these documents
are what a reviewer, an auditor and a new teammate read to understand *why* the tables look the
way they do, and what must happen when a column holding personal data is added.

**Owns**
- The domain map and the entity relationships (`overview.md`).
- The tenant isolation decision, how it is made real, and its test matrix (`tenancy.md`).
- The index catalogue, one entry per named access path (`indexes.md`).
- The retention register and the erasure register — the two gated files (`retention.md`,
  `erasure.md`).

**Does not own**
- DDL — `db/migrations/versions/`.
- The read predicate and pool sizing — `db/queries/`.
- Object storage layout, backups, encryption at rest — `infra/`.

## 2. Planned structure

```
db/schema/
  README.md        # this file
  overview.md      # domain map, invariants, identifier conventions, capacity sketch
  tenancy.md       # the isolation decision (predicate + RLS) and the 18-row test matrix
  indexes.md       # every index, with the query it serves
  retention.md     # GATED: table/column -> duration -> end-of-life action
  erasure.md       # GATED: table/column -> action -> verification query
```

## 3. Interfaces & contracts

**Inbound** — every migration. A revision that creates a personal-data column must append rows
to `retention.md` and `erasure.md` **citing its revision id**; `scripts/migrate-check.sh`
greps for exactly that and fails the build otherwise.

**Outbound** — `scripts/erasure-e2e-test.sh` enumerates `erasure.md` and runs each verification
query; `scripts/restore-drill.sh` replays it over a restored volume; the `retention_policies`
table (`0005_retention`) is the machine-readable copy of `retention.md`, tied back by
`introduced_by_revision`.

**Versioning** — these documents are versioned by the revision ids they cite. A changed
duration is a new migration with a new row, never an edit of an existing row in place.

## 4. Implementation plan

### P0 — done
- [x] `overview.md`, `tenancy.md`, `indexes.md` written for revisions `0001`–`0006`.
- [x] `retention.md` filled: 39 rows across PostgreSQL, object storage, Redis, RabbitMQ,
      Qdrant, logs and backups.
- [x] `erasure.md` filled: 22 rows, each with a count-only verification query.
- [x] `scripts/migrate-check.sh --json --offline` passes, privacy gate included.

### P0 — remaining
- [ ] Run the 18-row isolation matrix against a real PostgreSQL instance and record the output
      as acceptance evidence.
- [ ] Confirm encryption at rest on the data volume; without it, no real document is accepted.

### P1-P2
- [ ] Extend all five documents when `findings`, `approvals`, the provider registry and the RAG
      chunk inventory land — in the same change as their migrations.

## 5. Rules & constraints

- **No personal-data column without a row in both registers, citing the revision id.** Enforced
  by `scripts/migrate-check.sh`, not by good intentions.
- **An unknown retention duration blocks the column.** Unknown sensitivity is Sensitive.
- **A verification query returns counts or booleans, never content** — a proof that quoted the
  data it checked would itself be a leak. The `erasure_register` table enforces this with a
  `CHECK` requiring the query to begin with `select count`.
- **Every index entry names the query it serves.** No speculative index on a 1 GB budget.
- **Every index leads with `tenant_id`**, and `tenants_slug_key` is the single documented
  exception, because there the row *is* the tenant.
- These documents are updated in the **same change** as the code they describe.

## 6. Definition of Done

- [x] Contract documented and versioned by revision id.
- [ ] Isolation matrix executed against a live instance; evidence recorded.
- [x] No personal data in any example: fixtures use `.invalid` / `.example` placeholders.
- [x] Limits stated: durations, index watch list, capacity sketch.
- [ ] Metrics recorded: table sizes, index scan counts after one retention cycle.
- [x] Rollback: `db/migrations/rollback/plan-template.md`, plus a plan per revision docstring.
- [x] Every new store appears in both registers.
- [ ] End-to-end erasure test executed.
- [ ] Inter-tenant and log-leak tests executed.
- [x] Provider, region and legal basis recorded for each store in `retention.md`.

## 7. Related

- [`../README.md`](../README.md) — domains and per-store responsibilities
- [`../migrations/README.md`](../migrations/README.md) — the gate
- [`../queries/README.md`](../queries/README.md) — reads and pool
- [`../../scripts/migrate-check.sh`](../../scripts/migrate-check.sh) — the executable gate

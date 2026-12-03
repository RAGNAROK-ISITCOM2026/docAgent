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

**Outbound** — `db/tests/test_erasure_register_queries.py` checks that every table and column
named in an `erasure.md` verification query **exists** in the schema the migrations declare;
`scripts/erasure-e2e-test.sh` enumerates the **`Store` column** of both registers and requires a
verification step and a finite retention row per store family; `scripts/restore-drill.sh` replays
the register over a restored volume; the `retention_policies` table (`0005_retention`) is the
machine-readable copy of `retention.md`, tied back by `introduced_by_revision`.

This line previously said the e2e script "runs each verification query". It does not — it reads
column 1 and never executes the SQL, and it has never been run against a cluster. **Nothing yet
proves a query below returns 0 after a real erasure**; see `erasure.md` §"What actually runs".

**Versioning** — these documents are versioned by the revision ids they cite. A changed
duration is a new migration with a new row, never an edit of an existing row in place.

## 4. Implementation plan

### P0 — done
- [x] `overview.md`, `tenancy.md`, `indexes.md` written for revisions `0001`–`0006`.
      `0007_agui_event_journal` is registered in `retention.md` and `erasure.md` but is **not yet
      described in `overview.md`, `tenancy.md` or `indexes.md`** — those three still stop at
      `0006`.
- [x] `retention.md` filled: **72 rows across ten store families** — PostgreSQL, object storage,
      Redis, RabbitMQ, Qdrant, worker temp, logs / traces, Tinyauth, backups and the provider.
- [x] `erasure.md` filled: **53 rows**, each with a count-only verification check.
      Both counts were taken on 2026-12-03 by counting the rows whose `Store` cell names one of
      the ten families, and they replace a stale "63 / eleven families / 43" that had drifted as
      rows were added.
      **`LangGraph` is no longer one of the families, and that is the correction, not an
      omission.** The register previously carried the row with the caveat that it "has no
      runnable proof", because its verification query counted `run_checkpoint_refs` — a table no
      migration creates. A row that can never return a number is not a weaker proof than the
      others, it is the absence of one, and while it sat on the mutating checklists **no subject
      request of any kind could reach `completed`**, so the arts. 15 and 16 one-month deadlines
      were unmeetable by construction. It was therefore removed outright from both registers,
      from `services/api/app/privacy/{retention,stores,checklists}.py` and from
      `scripts/erasure-e2e-test.sh`, which is why the three vocabularies now count **17 policy
      ids / 10 families / 14 runtime ids**. The mechanism that caught it survives and is the part
      to keep: `privacy/stores.NOT_PROVISIONED` plus
      `checklists._assert_unprovisioned_stays_unprovable()`, which raises at **import** if a
      declared-but-absent store is ever marked `not-applicable` on a mutating right. That guard
      matters because `rights.store_proven` returns True for `not-applicable` on `state=done`
      alone — no timestamp, no residual count — so `not-applicable` is the one action that would
      let a phantom store report itself handled.
- [x] **Export artefact sink registered (2026-12-03), before any sink is wired.** The artefact
      object and its `manifest.json` sidecar each have a retention row and an erasure row. Two
      things the one-line predecessor got wrong: the duration (30 days, against 7 everywhere
      else) and the enumeration — `export_version` is 1-based and never overwritten and **no
      table records the keys**, so "HEAD per export key" had no key list to iterate. Erasure is
      a prefix LIST under `exports/{tenant_id}/{run_id}/`, with the run ids from
      `run_documents`.
- [x] **Store-family convergence (2026-12-03).** Five store families that
      `services/api/app/privacy/retention.py` and `scripts/erasure-e2e-test.sh` both knew about
      had **no row in either register**: LangGraph checkpoints, worker temporary files, Tinyauth
      identity, the provider's own copies, and already-delivered export copies (art. 19). Four of
      the five are registered now; the fifth, LangGraph, was registered and then **removed**,
      because registering a store nothing writes bought a row that could never return a count
      (see the `erasure.md` item above). Convergence does not mean every name ends up with a row
      — it means no name ends up with a *silent* one. `services/api/app/privacy/stores.py` is the single canonical registry
      mapping each retention policy id to its store family and its runtime id, and
      `services/api/tests/unit/test_store_vocabulary.py` (23 tests) keeps the three vocabularies
      total in every direction.
- [x] **The `Store` cell must classify under the release gate.**
      `scripts/erasure-e2e-test.sh` normalises a store name with `tr 'A-Z' 'a-z' | tr -cd 'a-z'`
      and fails on a name its `STORE_ALIAS` cannot map. `Qdrant *(optional, P2)*` normalised to
      `qdrantoptional` and **would already have failed that gate**; the parenthetical notes have
      moved out of the `Store` column into the adjacent one. Keep store names bare.
- [x] Both registers are now checked by `../tests/test_migration_chain.py` in two ways: a
      revision declaring `Personal data: YES` must be cited in both files, **and** every table any
      migration creates must be named in both — unconditionally, not only when it declares
      personal data. The weaker check alone would have let `run_claims` and `tenants` in with no
      row anywhere. That is the "same change" rule of CLAUDE.md section 8 enforced in the Python
      suite as well as in `scripts/migrate-check.sh`. Adding that guard is what turned up the
      missing `tenants` row in `erasure.md`, now written.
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

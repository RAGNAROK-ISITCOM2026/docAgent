# db/migrations — Migration discipline and the retention/erasure gate

> Deployment unit: data
> Spec sections: 09, 08A-F, 08A-G, 14
> Phase: P0 (tool, naming, isolation proof, seed policy), P1-P3 (expand/contract practice)

## 1. Responsibility

Every change to the PostgreSQL schema passes through this folder, in order, reviewed, and with a
rollback plan. Migrations are also a privacy control point: the project's Definition of Done makes
it impossible to add a store or a column holding personal data without declaring its retention and
erasure in the same change. This folder enforces that gate.

**Owns**
- Migration tool choice, file naming and ordering.
- Forward-only policy and the explicit rollback plan per migration.
- The expand/contract pattern for zero-downtime changes.
- Review rules, including the tenant-isolation proof a migration must carry.
- Seed and fixture policy.

**Does not own**
- The schema's shape and domain boundaries — `db/README.md`.
- Backup/restore and erasure replay — `infra/backup/`.
- Running migrations in a deployment — `infra/compose/` startup order, `scripts/`.

## 2. Planned structure

```
db/migrations/
  README.md                                   # this file
  alembic.ini                                 # Alembic configuration, single head enforced
  env.py                                      # loads DATABASE_URL by name, no inline secrets
  versions/
    0001_tenancy_identity.py                  # tenants, app_users, roles, user_roles
    0002_documents_versions_pointers.py       # documents, versions, s3_object_pointers, acl
    0003_jobs_runs_events.py                  # jobs, runs, run_events
    0004_audit_log.py                         # append-only, pseudonymized actors
    0005_retention_erasure_registers.py       # retention_policies, erasure_register, rights_requests
    0006_legal_basis_sensitivity.py           # legal basis per document type, sensitivity level
  checks/
    single_head.md                            # CI assertion: exactly one Alembic head
    tenant_isolation.md                       # the proof each migration must provide
    privacy_gate.md                           # retention + erasure tables updated in the same change
  rollback/
    plan-template.md                          # what to do if this migration must be undone
  seeds/
    dev/                                      # synthetic tenants, users, documents for local work
    test/                                     # deterministic fixtures for the test suites
```

## 3. Interfaces & contracts

**Inbound** — `DATABASE_URL` (name only) plus a migration-only database role with DDL rights.
Application roles have no DDL permission.

**Outbound** — a single ordered revision chain with exactly one head, applied by a one-shot
container that runs before `api` becomes healthy (see `infra/compose/`).

**Naming** — `NNNN_snake_case_summary.py`, zero-padded and monotonic, one logical change per file.
The revision message names the domain and the intent, not the mechanism ("add findings severity
index", not "alter table 3").

**Each migration file declares, in its docstring:** purpose; affected tables and columns; whether
any column holds personal data; the retention duration and erasure action for each such column;
the tenant-isolation consequence; the expand/contract phase (expand, backfill, or contract); and
the rollback plan.

## 4. Implementation plan

### P0
- [x] Adopt Alembic as the migration tool; `alembic.ini` and `env.py` are committed and the
      database URL is resolved **by name at runtime**, with `lock_timeout` 5 s and
      `statement_timeout` 15 min set on every migration session. Alembic itself is **not
      installed in this environment**, so the chain has never been applied; the static gates
      run with `scripts/migrate-check.sh --offline`.
- [x] Enforce a single head in CI: `scripts/migrate-check.sh` asserts it statically, without a
      database, and never auto-merges.
- [x] Write migrations `0001`–`0007` covering the P0 domains. Final names:
      `0001_tenancy`, `0002_documents`, `0003_jobs_runs`, `0004_rights`, `0005_retention`,
      `0006_audit_log`, `0007_agui_event_journal` — revision id equals the file stem, as the gate
      requires. `0007` adds the durable AG-UI event journal the realtime resume contract replays
      from: `run_events` (`0003`) is the worker's progress journal with a uuid `run_id` and
      SELECT-only api grants, so it could not serve as one. Its rows are codes and opaque
      identifiers with no content column at all, 7-day retention enforced in-row by `expires_at`,
      registered in both `../schema/retention.md` and `../schema/erasure.md` in the same change.
- [x] The chain is now covered by a Python suite as well as the shell gate: `../tests/`, 44 tests,
      which **executes** each `upgrade()` against a recording `op` and fails if a migration creates
      a table without row-level security. See `../tests/README.md`.
- [x] `0019_rights_request_intake` persists scoped request intake and pending store steps, with
      `target_document_id` registered in both privacy tables. It intentionally keeps requests at
      `received`; work and proof updates remain refused until identity verification is implemented.
- [ ] Add the CI check that every tenant-scoped table created or altered has `tenant_id`,
      a composite constraint preventing cross-tenant references, and an index leading with
      `tenant_id`.
- [ ] Add the CI privacy gate: if a migration adds a table or column flagged as personal data, the
      same change must touch `db/schema/retention.md` and `db/schema/erasure.md`, or the build fails.
- [ ] Add the inter-tenant leak test to the post-migration test run, so a schema change cannot
      silently open a read path.
- [x] Write `rollback/plan-template.md` and require a filled plan in every pull request. Each
      of the six revisions also carries its own rollback plan in its docstring, and two of them
      (`0004_rights`, `0006_audit_log`) **refuse to downgrade** while evidence exists.
- [x] Build synthetic seeds for dev and deterministic fixtures for test:
      `db/fixtures/synthetic/` (two fictitious tenants, `.invalid` contact points, hand-written
      uuids, hashes that are byte patterns).
- [ ] Add the CI seed-purity check that rejects any value outside the reserved domains.

### P1
- [ ] Practise expand/contract on the first live change: add `findings.severity` as nullable,
      backfill in a separate migration, then enforce `NOT NULL` in a third.
- [ ] Add the provider registry and activation log migrations with region and retention columns.

### P2
- [ ] Add RAG chunk bookkeeping columns (`embedding_model`, `embedding_version`, `dimension`,
      `embedding_provider`, expiry) with their retention and erasure entries in the same change.

### P3
- [ ] Add a partitioning or archival migration for `run_events` / `audit_log` if growth requires
      it, rehearsed on restored data first.

## 5. Rules & constraints

**Forward-only, with an explicit rollback plan.** Migrations are applied forward in production; a
`downgrade` is written where it is genuinely reversible, but the authoritative recovery path is
the written rollback plan: a compensating migration, a restore from backup plus erasure replay, or
a documented acceptance that the change is irreversible. "We can downgrade" is not a plan if the
downgrade drops data.

**Expand/contract for zero-downtime changes.** Three steps, three migrations, three deploys:
1. **Expand** — add the new nullable column, table or index; old and new code both work.
2. **Backfill** — migrate data in bounded batches with a resumable cursor; never one long
   transaction on the production volume.
3. **Contract** — enforce constraints and drop the old structure only after no deployed code reads
   it. Renames are expand/contract, never an in-place `ALTER ... RENAME`.

Long-running DDL takes a lock: use `CREATE INDEX CONCURRENTLY`, add `NOT VALID` constraints and
validate separately, and set a lock timeout so a migration fails fast instead of stalling the API.

**Correcting an applied revision in place — the standing hazard, and when a repair revision
becomes mandatory.** Several early revisions were corrected *in place* under unchanged revision
ids, with no `alter_column` anywhere in the chain: `0002_documents` (`original_filename`
nullability, `corpus_id` added) and `0003_jobs_runs` (the `payload_ref` bound). That was done on
an explicit premise — **nothing had ever been applied** — which was true when the edits were made
and is no longer true now that the chain has run.

The consequence is sharper than it first looks: **an edited revision passes CI on a clean database
and fails on every deployed one.** Alembic never re-runs a revision it has already stamped, so a
corrected revision reaches a *fresh* database and never an *existing* one. The development
database is correct only because it was built from the chain rather than migrated through the old
shape, so the hazard is latent rather than visible — the worst form for it to take.

The rule that follows:

- **The moment any database is stamped past an edited revision while still carrying the old
  shape, a repair revision is mandatory** — not optional, and not deferrable to whichever change
  next touches the table. Editing the original is then purely for the benefit of fresh databases.
- **A repair revision must be idempotent**, because one chain has to serve both a fresh database
  (where the corrected original already produced the right shape) and an already-stamped one
  (where it did not). `DROP ... IF EXISTS` then `ADD` is the pattern.
- `0012_payload_ref_bound` is the worked example: it repairs `run_events_payload_is_ref` on an
  existing database, while `0003` is corrected in place for fresh ones. Both were needed, because
  they reach different databases. Its `downgrade()` deliberately does **not** reinstate the old
  condition — see its docstring for why restoring a known-broken constraint is not a rollback.
- **This must be revisited before the first deployment, not after.** Every in-place correction
  still outstanding has to be either reproduced as a repair revision or shown unnecessary against
  a database stamped at the old shape. Once a deployment exists, the same decision costs a
  migration against live data instead of a file edit.

Prefer a new revision from here on: the premise that licensed in-place editing has expired.

**Review rules.** One logical change per migration. No data migration mixed with a schema change
in the same file. A reviewer checks: single head; naming; the docstring declarations; the
tenant-isolation proof; the privacy gate; the rollback plan; the index justification; and that the
migration was actually run against a restored copy of production-shaped data.

**How a migration proves tenant isolation holds.** The migration's checks section must show, for
each table it creates or alters: `tenant_id` present and `NOT NULL`; foreign keys composite so a
child row cannot point at another tenant's parent; every new index leading with `tenant_id`; and
the inter-tenant leak test extended to cover any new read path, failing before the change and
passing after. A new table with no isolation statement is rejected.

**Seed and fixture policy.** Synthetic data only. Never a client document, never a real name,
email, address, identifier or scanned page — not in `seeds/`, not in a test attachment, not in a
screenshot committed for a review. Fixtures are deterministic and generated, French / Modern
Standard Arabic / bilingual where OCR paths need coverage. Production data is never copied into a
development environment, with or without a filter.

**Hard gate from the project Definition of Done.** Every new store or column that holds personal
data must be added to the **retention** and **erasure** tables in the **same change**. No
follow-up ticket, no "next sprint". The migration that creates the column and the edit to
`db/schema/retention.md` and `db/schema/erasure.md` land together, or neither lands.

**Never** run a migration manually against production outside the pipeline, never edit an applied
revision in place, and never run a destructive migration without an explicit confirmation flag.

## 6. Definition of Done

- [ ] Migration contract documented and versioned; naming and ordering enforced in CI.
- [ ] Tests: single-head check, migrate-up on a clean database, migrate-up on a restored snapshot,
      post-migration inter-tenant leak test, backfill resumability test, seed-purity check.
- [ ] Migration logs carry `correlation_id` and contain no row values.
- [ ] Lock timeout, statement timeout, batch size and retry policy set for every backfill.
- [ ] Metrics and acceptance evidence: migration duration, rows touched, lock wait observed.
- [ ] Operator doc with the apply procedure and the filled rollback plan.
- [ ] Retention and erasure tables updated in the same change for every personal-data column.

## 7. Related

- [`../README.md`](../README.md) — schema domains, isolation strategy, per-store responsibilities
- [`../../infra/compose/README.md`](../../infra/compose/README.md) — migration step in startup order
- [`../../infra/backup/README.md`](../../infra/backup/README.md) — restore plus erasure replay
- [`../../scripts/README.md`](../../scripts/README.md) — migration helpers and leak/erasure tests
- Spec: 09 (data architecture), 08A-F (retention), 08A-G (erasure), 14 (Definition of Done)

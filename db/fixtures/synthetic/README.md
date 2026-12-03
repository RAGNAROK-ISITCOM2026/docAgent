# db/fixtures/synthetic — the seed set, file by file

> Deployment unit: data (development and test only)
> Spec sections: 09, 14
> Phase: P0

## 1. Responsibility

The concrete rows. Everything in this folder is invented: two fictitious tenants, four
fictitious people, three fictitious documents whose bytes do not exist, and hashes that are
hand-written byte patterns rather than hashes of anything. **Nothing here is real, and nothing
real may ever be added here.**

## 2. Planned structure

| File | Rows | Why it exists |
| --- | --- | --- |
| `001_tenancy.sql` | 2 tenants, 5 users, 5 memberships | tenant ALPHA is the subject, BETA is the attacker in every isolation probe |
| `002_retention_policies.sql` | 5 policies, 1 proven purge run | the machine-readable mirror of `db/schema/retention.md`; loaded before documents because of the FK |
| `003_documents.sql` | 4 documents, 2 versions, 3 IR blocks | one document per intake state, including a quarantined one with no legal basis |
| `004_jobs_runs.sql` | 3 jobs, 2 runs, 6 events | a success, a dead letter, and a queued job for the worker-claim query |
| `005_rights_audit.sql` | 1 request, 7 steps, 2 register entries, 4 audit rows | the end-to-end erasure fixture, deliberately left open on its `backups` step |
| `010_isolation_probe.sql` | no inserts | matrix rows 1-11 as pure SQL; every result must be 0 |

Load in file-name order, after `alembic upgrade head`:

```bash
for f in db/fixtures/synthetic/00*.sql; do psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f "$f"; done
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/fixtures/synthetic/010_isolation_probe.sql
```

## 3. Interfaces & contracts

**Identifier convention** — hand-written uuids with a readable tail, so a fixture id is never
mistaken for a real one:

| Prefix / tail | Meaning |
| --- | --- |
| `…0000000000a1` / `…0000000000b1` | tenant ALPHA / BETA |
| `…00000000a10x` | ALPHA's users (admin, editor, reader, auditor) |
| `…0000000f0a0x` | ALPHA's documents |
| `…00000000c10x` / `…00000000d10x` | retention policies / purge runs |
| `…00000000e10x` / `…00000000e90x` | jobs / runs |
| `…000000009a01` / `…000000009b0x` / `…000000009c0x` | rights request / steps / register entries |

**Contact points** are `*@alpha.invalid` and `*@beta.invalid` (RFC 2606). Names are
`Personne Fictive Un` … `Quatre`. Tenant names contain `fictif`.

## 4. Implementation plan

- [x] Cover every intake state, including the fail-closed ones.
- [x] Cover every store in the rights-request step list, including `not_applicable` (Qdrant off)
      and `pending` (backups).
- [ ] CI load + probe.
- [x] Seed-purity check (reject any value outside the reserved domains).

## 5. Rules & constraints

- Row-level security is `FORCE`d, so every file sets `docagent.tenant_id` with `SET LOCAL`
  before writing. Loading the seeds therefore **tests** the isolation mechanism rather than
  working around it.
- `document_blocks` carries geometry, provenance, confidence and hashes — and **no text**. A
  fixture that added block text would contradict the schema's reason for existing.
- The audit rows use coded actions (`document.read`, `acl.sensitivity`) because the table's
  `CHECK` constraints accept nothing else.
- Never loaded against a database that holds real documents.

## 6. Definition of Done

- [x] Every file documented with its row counts and its purpose.
- [x] Deterministic: fixed uuids, fixed timestamps.
- [x] No personal data; no real content; no plausible-looking real identifier.
- [ ] Executed in CI with the probe returning 0 for every query.

## 7. Related

- [`../README.md`](../README.md) — fixture policy
- [`../../schema/tenancy.md`](../../schema/tenancy.md) — the matrix rows 1-11 implemented by
  `010_isolation_probe.sql`
- [`../../schema/erasure.md`](../../schema/erasure.md) — the queries `005_rights_audit.sql` seeds

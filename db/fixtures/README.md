# db/fixtures — synthetic seeds and deterministic test data

> Deployment unit: data (development and test only)
> Spec sections: 09, 14
> Phase: P0

## 1. Responsibility

Seed data for local work and deterministic fixtures for the test suites — **synthetic only**.
These files exist so the inter-tenant matrix, the retention purge and the end-to-end erasure
test have something concrete to run against, without a single real document or person ever
entering the repository.

**Owns**
- Two fictitious tenants with the full role set, documents in each intake state, a finished and
  a dead-lettered job, a rights request with a step per store, and a short audit trail.
- The SQL isolation probe that implements rows 1-11 of the matrix in
  `db/schema/tenancy.md`.

**Does not own**
- The schema — `db/migrations/`. The fixtures are loaded *after* `alembic upgrade head`.
- Object-storage fixtures and sample scans — `services/worker-ocr/` test assets.
- The assertions themselves — `scripts/` and the test suites.

## 2. Planned structure

```
db/fixtures/
  README.md
  synthetic/
    README.md
    001_tenancy.sql            # tenants ALPHA + BETA, users, memberships
    002_retention_policies.sql # policies mirroring db/schema/retention.md, one proven sweep
    003_documents.sql          # documents, versions, Document IR blocks (hashes, no text)
    004_jobs_runs.sql          # a succeeded job, a queued job, a dead-lettered job
    005_rights_audit.sql       # an erasure request, its step per store, the audit trail
    010_isolation_probe.sql    # matrix rows 1-11 as pure SQL; every result must be 0
```

## 3. Interfaces & contracts

**Inbound** — a database at revision `0006_audit_log`. Load order is the file-name order; 002
precedes 003 because `documents.retention_policy_id` references `retention_policies`.

**Outbound** — fixed, hand-written uuids, so tests can reference a row by constant:
`…0000a1` is tenant ALPHA, `…0000b1` is tenant BETA, `…0f0a01` is ALPHA's first document. The
pattern is deliberately unlike a generated uuid, so a real identifier can never be mistaken for
a fixture one.

**Loading them exercises the isolation mechanism**, it does not bypass it: row-level security is
`FORCE`d, so each file issues `SET LOCAL docagent.tenant_id` before writing. A seed that forgets
it inserts nothing — the same failure mode the API would have.

## 4. Implementation plan

### P0 — done
- [x] Two tenants, four roles in ALPHA, one attacker tenant BETA with its own document.
- [x] A document per intake state: clean/Internal, clean/Sensitive, quarantined with no legal
      basis (so `is_processable` computes to false).
- [x] Document IR blocks with provenance, confidence, geometry and hashes — **no block text**.
- [x] Jobs, runs and journal events using codes and counters only.
- [x] A rights request whose `backups` step stays `pending`, so the request stays open: the
      fixture proves the fail-closed path, not only the happy one.
- [x] The SQL isolation probe.

### P0 — remaining
- [ ] Wire the probe into CI after `alembic upgrade head`.
- [ ] Add a seed-purity check: no value outside `.invalid` / `.example`, no real name pattern.

### P1-P2
- [ ] French / Modern Standard Arabic / bilingual OCR fixtures when those paths need coverage —
      generated, never scanned from a real page.

## 5. Rules & constraints

- **Synthetic only.** Never a client document, a real name, contact point, address, identifier
  or scanned page — not here, not in a test attachment, not in a screenshot committed for
  review. Production data is never copied into a development environment, with or without a
  filter.
- Contact points use the RFC 2606 reserved domains `.invalid` / `.example`; names are
  transparently fictitious (`Personne Fictive Un`); tenant names carry the word `fictif`.
- **Deterministic.** Fixed uuids and fixed timestamps, so a test asserts an exact value rather
  than a tolerance.
- Fixtures are **never** loaded into an environment that holds real documents, and the loader
  refuses a database whose `tenants` table already has a row outside the fixture set.
- Hashes are hand-written byte patterns (`decode(repeat('a1',32),'hex')`), not hashes of real
  content, and they satisfy the `octet_length(...) = 32` checks.

## 6. Definition of Done

- [x] Load order and identifier conventions documented.
- [ ] Loaded in CI; the isolation probe runs and returns 0 everywhere.
- [x] No personal data: every value is synthetic by construction.
- [x] Bounded: the whole seed is a few dozen rows, loadable in under a second.
- [ ] Seed-purity check in CI.
- [x] Reset procedure: drop the throwaway database; fixtures are never applied to production.

## 7. Related

- [`synthetic/README.md`](synthetic/README.md) — per-file detail
- [`../schema/tenancy.md`](../schema/tenancy.md) — the matrix the probe implements
- [`../migrations/README.md`](../migrations/README.md) — the seed and fixture policy

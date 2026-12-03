# db/tests — the migration suite: RLS coverage, chain integrity, privacy declarations

> Deployment unit: data
> Spec sections: 09, 08A, 11
> Phase: P0

## 1. Responsibility

`db/` had **no tests at all**: no `tests/`, no `pyproject.toml`, and it was in no CI Python loop.
That mattered most for `../migrations/tenancy_rls.py`, which generates the `ENABLE`/`FORCE ROW
LEVEL SECURITY` statements, the per-table `<table>_tenant_isolation` policies and `append_only()`.
That file is the **database half of tenant isolation** — the backstop for a forgotten
`WHERE tenant_id = :tenant_id` — and it was entirely unverified.

This suite verifies the DDL the migrations *generate*, and the declarations they *carry*. It needs
no PostgreSQL.

**Owns**
- That `tenancy_rls.py` emits the statements the isolation model claims: enabled **and** forced,
  `USING` **and** `WITH CHECK`, the `NULLIF`-guarded GUC read, a per-table policy name, and an
  exact inverse in `drop_tenant_rls`.
- That every table a migration creates is put behind row-level security **in the same migration**.
- That the journals cannot be rewritten, by whichever of the two mechanisms each one uses.
- That no role is granted `ALL`, that every grant names a known application role, and that no
  generated DDL contains a credential.
- Chain integrity: one root, one head, every `down_revision` resolving, contiguous numbering.
- That every revision carries all eight declaration labels **filled in**, that no `TODO(...)`
  survives, and that a revision declaring `Personal data: YES` is cited in both schema registers.
- Cross-package drift: `agui_event_journal`'s accepted event types against
  `services/api/app/realtime/events.py:EventType`, and its retention against
  `services/api/app/privacy/retention.py`.

**Does not own**
- Anything that needs a live cluster: that the policies actually deny, that the migrations apply,
  that a purge deletes. Those are `../../scripts/migrate-check.sh` (without `--offline`),
  `../../scripts/erasure-e2e-test.sh` and `../../scripts/restore-drill.sh`. **[NEEDS-HOST]**
- The application-side ACL predicate — `../queries/acl.md` and
  `services/api/tests/unit/test_acl_predicate.py`. That layer stays **primary**; RLS is the
  backstop, and this suite only proves the backstop is armed.

## 2. Structure

```
db/tests/
  README.md                     # this file
  conftest.py                   # the `rls` and `version_files` fixtures
  helpers.py                    # REPO_ROOT, VERSIONS, RecordingOp (importable under importlib mode)
  test_tenancy_rls.py           # 22 tests: the helper's generated DDL, statement by statement
  test_migration_chain.py       # 22 tests: chain, RLS coverage by execution, declarations, drift
```

`helpers.py` holds the shared objects rather than `conftest.py`, so test modules can import them
directly under pytest's `--import-mode=importlib` — the same arrangement
`services/api/tests/factories.py` uses.

## 3. Interfaces & contracts

**Inbound**
- `../migrations/tenancy_rls.py` — imported with its `op` replaced by `helpers.RecordingOp`, which
  captures every statement instead of executing it.
- `../migrations/versions/*.py` — loaded by path, the way Alembic loads them, then `upgrade()` is
  **executed** against a recording `op` and recording `tenancy_rls` entry points. That is what
  makes the RLS-coverage test structural: it does not care how the call was written.
- `../schema/retention.md`, `../schema/erasure.md`, `../README.md` — read as text for the citation
  and register checks.
- `services/api/app/realtime/events.py`, `services/api/app/privacy/retention.py` — read as **source
  text via `ast`**, never imported, so `db/` keeps no dependency on `services/api`.

**Outbound** — none. The suite writes nothing, connects to nothing, and reads no secret.

**Events** — none.

## 4. Implementation plan

### P0
- [x] `pyproject.toml` so `cd db && python -m pytest` works and CI can run it.
- [x] `test_tenancy_rls.py`: enabled and forced; `USING` and `WITH CHECK`; the `NULLIF`-guarded
      `current_setting('docagent.tenant_id', true)`; per-table policy name; non-default tenant
      column; exact inverse on drop; idempotent drop; `append_only` revoking from every role in
      `ALL_ROLES`; the per-row trigger that also binds the owner; `grant` never emitting `ALL`;
      roles created `NOLOGIN NOINHERIT` and idempotently, with no password in DDL; no credential
      in any generated statement.
- [x] `test_migration_chain.py`: one root and one head; every `down_revision` resolves; contiguous
      numbering from 0001; house naming; `upgrade`/`downgrade` present; **every created table gets
      RLS**; no migration arms RLS on a table it did not create; the journals are immutable;
      `audit_log`'s only lawful removal names both the purge setting and the row's own expiry; no
      `GRANT ALL`; every grant names a known role; all eight declarations present and non-empty;
      no surviving `TODO(`; `Personal data: YES` cited in both registers; no retention declaration
      saying "indefinitely"; no credential; event-type and retention drift guards.
- [ ] **[NEEDS-HOST]** Apply the chain to a real PostgreSQL and assert the policies actually deny:
      two tenants, one table, one `SELECT` without a predicate, zero rows. No test here proves
      that, and this suite must not be read as proving it.
- [ ] Add `db` to the CI Python loop in `.github/workflows/ci-cd.yml` (infra unit's file) and to
      `scripts/ci-verify-tenant-scoping.sh`, which does not scan `db/`.
- [ ] Constraint and foreign-key behaviour tests (needs a live instance).

### P1
- [ ] A test that every table in `../schema/retention.md`'s register exists in some migration, and
      the reverse, so the register cannot drift from the schema in either direction.

## 5. Rules & constraints

- **This suite proves the generated DDL, not the running database.** Nothing in it may be cited as
  evidence that tenant isolation holds in a deployed system; that needs the live gate above.
- Never connect to a database, never read `DATABASE_URL`, never print a value — these tests assert
  on statement text and column **names** only.
- A test here asserts one property and says which isolation or privacy claim it pins. A test whose
  docstring cannot name the claim is a test that does not know what it is for.
- Reading `services/api` source with `ast` is deliberate: a real import would make `db/` depend on
  the API package and couple two deployment units for the sake of a drift check.
- When a migration adds a table, this suite fails until the table is behind RLS. That is the point;
  the fix is the migration, never a change here.

## 6. Definition of Done

- [x] Input/output contract documented: fixtures in `conftest.py`, helpers in `helpers.py`.
- [x] Unit and security tests: 44 passing (`cd db && python -m pytest` -> `44 passed`).
- [x] Logs: the suite emits none and asserts the DDL carries no credential.
- [x] Limits: no I/O, no network, no database; the whole suite runs in under a second.
- [x] Metrics recorded: 44 tests, 0 failures, measured 2026-12-03.
- [ ] Operator documentation: the live-cluster gate is still **[NEEDS-HOST]**.
- [ ] In CI: `db` is not yet in the workflow's package list.

## 7. Related

- [`../migrations/README.md`](../migrations/README.md) — the migration gate and the eight declarations
- [`../schema/tenancy.md`](../schema/tenancy.md) — the isolation model and its leak-test matrix
- [`../queries/acl.md`](../queries/acl.md) — the application predicate, which stays primary
- [`../../scripts/migrate-check.sh`](../../scripts/migrate-check.sh) — the executable chain gate
- [`../../services/api/app/policy/README.md`](../../services/api/app/policy/README.md) — the other half of isolation

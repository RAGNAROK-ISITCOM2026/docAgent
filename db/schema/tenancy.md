# db/schema/tenancy.md — tenant isolation strategy and the isolation test matrix

> Phase: P0. Applies to every table created by `0001_tenancy` … `0006_audit_log`.

## 1. The decision, stated explicitly

**Isolation is enforced by an application predicate AND by row-level security. Both are real
DDL in the migrations; neither is documentation.** The question "RLS or an enforced predicate?"
has one honest answer for this project: the predicate is *primary*, RLS is the *backstop*, and
composite foreign keys make a third class of leak structurally impossible.

| Layer | Status | What it catches | Why it is not sufficient alone |
| --- | --- | --- | --- |
| **1. Application predicate** (`queries/acl.md`) | **primary** | everything, including the role and sensitivity dimension (`reviewer` vs `reader` vs `auditor`, Sensitive documents, RAG opt-in) | it is code, and code can forget. A reviewer cannot prove by inspection that every future read path carries it |
| **2. Row-level security**, `ENABLE` + `FORCE`, policy on `docagent.tenant_id` | **backstop** | a forgotten or wrongly-joined predicate: the query returns zero rows instead of another tenant's row | it only knows `tenant_id`. Expressing "a reader may not read a Sensitive document" in a policy would put business rules in DDL and make them untestable from the API's unit tests |
| **3. Composite foreign keys** on `(tenant_id, parent_id)` | **structural** | a child row pointing at another tenant's parent — rejected at write time, with no runtime check at all | it protects relationships, not reads |

**Why the predicate is primary and not RLS.** The ACL is not a tenant filter. A read must also
satisfy role, document sensitivity, quarantine state and RAG opt-in, and must be *re-checked on
the result* (project rule: before **and** after). A policy that encoded all of that would be
business logic in DDL: hard to unit-test, invisible to the API's own tests, and a lock-taking
migration every time a rule changes. So the ACL lives in the API, in one reviewed place.

**Why RLS is mandatory anyway and not "defence-in-depth theatre".** The cost of a forgotten
`WHERE tenant_id = ...` is a cross-tenant disclosure — the single worst failure this platform
can have. RLS converts that from a breach into an empty result set. It is `FORCE`d so the table
owner is subject to it too, which means a migration or a psql session by the owner role is not
a hole.

## 2. How it is made real

- `tenant_id uuid NOT NULL` on all sixteen tables. `tenants.tenant_id` *is* the tenant key, so
  the rule "every table carries `tenant_id`" holds with no exception to remember.
- `ALTER TABLE <t> ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY`, and one policy per
  table (`tenancy_rls.enable_tenant_rls`):

  ```sql
  CREATE POLICY <t>_tenant_isolation ON <t>
    USING      (tenant_id = nullif(current_setting('docagent.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = nullif(current_setting('docagent.tenant_id', true), '')::uuid);
  ```

  `current_setting(..., true)` returns NULL when the setting is absent, `NULLIF` turns the empty
  string into NULL too (a bare `''::uuid` would raise instead of denying), and `tenant_id =
  NULL` is NULL — not true. **Unset setting means zero rows: fail closed.**
- The API and the workers `SET LOCAL docagent.tenant_id = :tenant_id` as the first statement of
  every transaction. A platform-wide job (retention sweep, erasure replay) therefore **loops
  tenant by tenant**; it cannot scan across tenants in one statement, and that is the intended
  cost.
- Three non-login group roles with per-table least privilege: `docagent_api`,
  `docagent_worker`, `docagent_auditor`. Nobody is granted `ALL`. Nobody may `UPDATE`
  `audit_log`. Only `docagent_worker` may remove an expired audit row.
- Every index leads with `tenant_id`, and `document_versions`, `document_blocks`, `runs`,
  `run_events` and `audit_log` have **tenant-leading primary keys** — so no index in the schema
  offers a cross-tenant scan path even to a sequential-scan plan.

## 3. The isolation test matrix

Two tenants, `A` and `B`, seeded from `db/fixtures/synthetic/`. `B` is the attacker and knows
`A`'s identifiers (the hard case: guessing is not the threat, a leaked id is).

| # | Attack | Executed as | Expected |
| --- | --- | --- | --- |
| 1 | `SELECT` a row of `A` by exact primary key | `docagent_api`, `docagent.tenant_id = B` | 0 rows |
| 2 | Same, but the predicate is **deliberately omitted** (the forgotten-`WHERE` test) | same | 0 rows — RLS alone must carry it |
| 3 | Same with `docagent.tenant_id` **unset** | same | 0 rows on every table |
| 4 | Same with `docagent.tenant_id` set to the empty string | same | 0 rows, **no error** |
| 5 | `INSERT` a row carrying `tenant_id = A` | `docagent.tenant_id = B` | refused by `WITH CHECK` |
| 6 | `INSERT` a `document_versions` row for `A`'s `document_id` under `tenant_id = B` | `docagent.tenant_id = B` | refused by the composite FK |
| 7 | `INSERT` a `memberships` row for `A`'s `user_id` under `tenant_id = B` | same | refused by the composite FK |
| 8 | Join `documents` × `document_blocks` with no tenant predicate | same | 0 rows |
| 9 | `SELECT count(*)` and `max(created_at)` over each table — the **aggregate leak**, where a count is already a disclosure | same | 0 / NULL |
| 10 | `EXISTS` probe by id — a boolean leak | same | false |
| 11 | Error-message probe: insert a duplicate value that exists only in `A` | same | unique violation must name the constraint, never the conflicting value |
| 12 | `A`'s `reader` reads a Sensitive document of `A` | API, role `reader` | refused by the ACL predicate (RLS would have allowed it — this is why layer 1 is primary) |
| 13 | `platform_admin` with no tenant grant reads `A`'s documents | API | refused; allowed only through a time-boxed, reason-coded `memberships` row, and the access is in `audit_log` |
| 14 | Expired time-boxed grant | API | refused from `expires_at` onward |
| 15 | `A`'s `auditor` reads `A`'s `audit_log`; `B`'s `auditor` tries the same | API | allowed / 0 rows |
| 16 | Cache probe: a Redis key without `tenant_id` + `user_id` + ACL version + corpus | API | no such key may exist — the cache helper refuses to build it |
| 17 | Erasure of `A`'s document leaves nothing addressable from `B` or from `A` | `erasure-e2e-test.sh` | every register query returns 0 |
| 18 | Log-leak: no tenant name, file name, address or excerpt in any log line | `log-leak-test.sh` | 0 matches |

Rows 1–11 are pure SQL and run against a throwaway database; 12–18 need the API plane and run
in the integration suite. **The suite is a release gate.** A new read path with no row here is
an incomplete change, and `db/migrations/README.md` section 5 refuses the migration.

## 4. Known limits, written down rather than discovered later

- RLS protects *rows*, not *columns*. A query that correctly selects its own tenant's rows but
  returns `original_filename` to a `reader` who should not see it is an ACL bug; only layer 1
  catches it.
- `FORCE ROW LEVEL SECURITY` applies to the owner, so **any** DDL or maintenance that reads
  tenant rows as the owner must set `docagent.tenant_id` first. Two `downgrade()` functions
  (`0004_rights`, `0006_audit_log`) drop their policies *before* checking for evidence,
  precisely because an owner read would otherwise see an empty table and wrongly allow the
  change.
- A connection-pooler in transaction mode must not multiplex a session that set
  `docagent.tenant_id` with `SET` instead of `SET LOCAL`. The API uses `SET LOCAL` only; see
  [`../queries/pool.md`](../queries/pool.md).
- `audit_log` has no FK to `users` on purpose, so an anonymised actor keeps their pseudonym for
  the remaining audit window. That is a documented, lawful retention limit — not a leak, and
  the subject is told so explicitly.

## 5. Related

- [`../queries/acl.md`](../queries/acl.md) — the canonical predicate
- [`overview.md`](overview.md) · [`indexes.md`](indexes.md) · [`erasure.md`](erasure.md)
- [`../migrations/README.md`](../migrations/README.md) — the isolation proof a migration carries

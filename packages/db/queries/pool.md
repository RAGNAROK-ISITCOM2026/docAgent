# db/queries/pool.md — connection pool sizing inside the 1 GB PostgreSQL budget

> Phase: P0. Host: one VPS, 8 GB RAM / 4 vCPU / 0 GPU. PostgreSQL's share is **1 GB**
> (`infra/README.md`), and ≥ 1 GB must stay free for the system.

## 1. The arithmetic, not a convention

A PostgreSQL connection is a process. On a 4 vCPU host, more than a handful of *active*
connections does not add throughput — it adds context switches and memory. So the pool is sized
from the budget downward, not from convenience upward.

```
Server memory, steady state
  shared_buffers                    256 MB     (25 % of the 1 GB share)
  maintenance_work_mem               64 MB     (one autovacuum worker at a time)
  wal_buffers                        16 MB
  per-backend private memory   24 × ~9 MB = 216 MB   (backend overhead + catalogue caches)
  work_mem peak           24 × 4 MB × 1 node = 96 MB (4 MB × max_connections, one sort each)
  autovacuum workers                 2 × 64 MB shared with maintenance_work_mem
  ------------------------------------------------------
  worst case                       ~650 MB     -> 350 MB headroom inside the 1 GB share
```

`work_mem` is deliberately small (4 MB). Nothing in the P0 query set sorts a large set: every
read is `tenant_id`-prefixed, index-ordered and `LIMIT`ed. A query that needs more than 4 MB of
sort space is a query to fix, not a reason to raise the setting globally — raise it with
`SET LOCAL` for that one statement, in the one place that needs it.

## 2. The allocation

| Consumer | Processes | Pool per process | Max | Rationale |
| --- | --- | --- | --- | --- |
| `api` (FastAPI) | 2 workers | `min_size=1, max_size=5` | **10** | CPU priority goes to the API. 5 is above the 4 vCPU count, which is enough to overlap I/O without queueing on the CPU |
| `worker-ocr` | 1 | `min_size=1, max_size=2` | **2** | OCR concurrency is 1 at start; the second slot is for the status write while a page is processing |
| `worker-agent` | 1 | `min_size=1, max_size=2` | **2** | same shape |
| `worker-privacy` (purge, rights) | 1 | `min_size=0, max_size=2` | **2** | idle most of the time, so `min_size=0` holds nothing open |
| migrations (one-shot) | 1 | `NullPool`, 1 connection | **1** | a migration must not hold slots that belong to the API; `env.py` uses `NullPool` |
| operator / monitoring | — | — | **4** | `postgres_exporter`, one psql, plus `superuser_reserved_connections = 3` |
| **`max_connections`** | | | **24** | sum above, with no slack for a surprise. A surprise should fail fast, not succeed quietly |

## 3. Timeouts — fail fast, never queue silently

| Setting | Value | Where | Why |
| --- | --- | --- | --- |
| pool acquire timeout | **2 s** | api | an exhausted pool returns a typed `503` with `Retry-After`, it does not stall the request |
| `statement_timeout` | **5 s** | api role | no interactive read may exceed it; long work is a job |
| `statement_timeout` | **60 s** | worker role | a batch statement, still bounded |
| `lock_timeout` | **5 s** | migration role | DDL yields to the API instead of queueing behind it (`env.py`) |
| `statement_timeout` | **15 min** | migration role | the ceiling for one DDL statement (`env.py`) |
| `idle_in_transaction_session_timeout` | **60 s** | all roles | a forgotten open transaction holds locks and blocks vacuum |
| `tcp_keepalives_idle` | 60 s | all | a dead client's backend is reaped |
| connect timeout | 10 s, 3 attempts, backoff 2/4 s | api, workers | bounded retry, then a typed error |

**Pool exhaustion is a defined behaviour, not an incident to discover.** The acquire timeout
expires, the API returns the structured error envelope with a code and `Retry-After`, and the
event is a metric. Queueing requests behind a full pool turns a small overload into a
cascading outage.

## 4. Pooler and the tenant binding

[`acl.md`](acl.md) requires `SET LOCAL docagent.tenant_id` as the first statement of every
transaction. That is what makes transaction-mode pooling safe:

- **Session-mode** pooling (or no pooler) is always safe.
- **Transaction-mode** pooling is safe **only** with `SET LOCAL`, because the binding dies with
  the transaction. A plain `SET` would leak one tenant's binding into the next request that
  borrows the connection. The API never issues a plain `SET`.
- **Statement-mode** pooling is **forbidden**: it cannot keep a multi-statement transaction on
  one connection, so the binding and the read would land on different backends.

At this scale PgBouncer is not deployed: 24 connections is already the budget, and a pooler in
front of a pool would add a hop and a failure mode for no memory saving. Revisit only if the
API grows past two processes.

## 5. Roles

Three non-login group roles, created by `0001_tenancy`, granted per table with no `ALL`
anywhere: `docagent_api`, `docagent_worker`, `docagent_auditor`. The connecting roles are
separate login roles that inherit one group each; their passwords live in the environment and
are read **by name** at runtime, never in a file in this repository. The migration role is the
only one with DDL rights and it is not the API's role.

### 5a. Making the roles take effect — the operator procedure

**State as measured, 2026-12-03. Row-level security is correct and entirely inert.**

```
docagent          super=t  bypassrls=t  canlogin=t   <- the api AND the workers connect as this
docagent_api      f f f
docagent_worker   f f f
docagent_auditor  f f f
memberships into the app roles: 0
tables with RLS ENABLED and FORCED: 25 of 25
```

A superuser holding `BYPASSRLS` ignores both policies and grants, and the three group roles cannot
be connected as at all, so none of the 25 policies or 75 grants affects a single query. What *is*
verified by execution is that the machinery works the moment a real role is assumed — `SET ROLE
docagent_worker` then INSERT/UPDATE/DELETE on `run_documents`, `run_claims` or `document_acl`
returns `permission denied`, SELECT succeeds, and `docagent_api` with no `docagent.tenant_id`
bound returns 0 rows. The policies and grants are right; nothing connects as a role they apply to.

`0013_app_role_login` supplies the missing half from the database side: three connecting roles
(`docagent_api_login`, `docagent_worker_login`, `docagent_auditor_login`), each `LOGIN INHERIT
NOSUPERUSER NOBYPASSRLS` and a member of exactly one group, created with **no password** so they
cannot authenticate until an operator configures one. It deliberately stops there.

**Steps 2 and 3 are operator actions and cannot be migrations.** The reason is structural rather
than a preference: the migration *runs as* the role that must lose `SUPERUSER`, and it needs that
attribute to create roles and alter the schema — so the chain would break at its next DDL
statement. And if that role is the cluster's only superuser, dropping the attribute is
irreversible from inside, because nothing left can grant it back. That is a lockout, not a
migration.

1. **Apply the chain** to at least `0013_app_role_login` (`scripts/migrate.sh --target <env>`).
   Verify: `select rolname, rolcanlogin, rolsuper, rolbypassrls from pg_roles where rolname like
   'docagent%_login'` → three rows with `canlogin=t`, `super=f`, `bypassrls=f`.
2. **Set a secret for each connecting role**, from the environment — never from a file in this
   repository and never in a migration. Then point each service's `DATABASE_URL` at its own role:
   the api at `docagent_api_login`, each worker at `docagent_worker_login`, the audit reader at
   `docagent_auditor_login`. The migration runner keeps its own DDL-capable role, which is **not**
   the api's — that separation is the whole point of §5.
3. **Remove `SUPERUSER` and `BYPASSRLS` from the role the services previously connected as.**
   Confirm a *separate* break-glass superuser exists first, or this is a lockout:
   `ALTER ROLE <previous_role> NOSUPERUSER NOBYPASSRLS;`
   Until this step, steps 1 and 2 change nothing observable — a superuser bypasses the policies
   regardless of which groups it belongs to.
4. **Verify isolation is in force**, as the api's role and not as a superuser:
   - with no GUC bound: `select count(*) from documents` → `0` (deny by default, not an error);
   - with tenant A bound: a count of tenant B's rows → `0`;
   - `select count(*) from pg_class where relnamespace='public'::regnamespace and relkind='r'
     and not (relrowsecurity and relforcerowsecurity)` → `0`;
   - `insert into run_documents …` as the worker's role → `permission denied`.

**Until step 3 is done, treat every passing inter-tenant test as unproven.** A leak test run as a
superuser passes because the policy is skipped, not because it holds — it would pass against a
database with no policies at all, which is the definition of a test that cannot fail. The
in-statement `tenant_id` predicate is what genuinely holds meanwhile, which is why
`composition.py` writes it out even where it looks redundant and why that was the right call. But
that is one control, not the two that defence in depth claims.

## 6. Measuring it

| Metric | Source | Alert |
| --- | --- | --- |
| pool in-use / size, acquire wait P95 | api metrics | wait P95 > 100 ms |
| `pg_stat_activity` count by state | exporter | `active` > 8 sustained (more than 2× vCPU) |
| `idle in transaction` count | exporter | > 0 for more than 60 s |
| acquire timeouts per minute | api metrics | > 0 is a capacity signal |
| `pg_stat_database.deadlocks`, `xact_rollback` | exporter | any deadlock is investigated |
| cache hit ratio `blks_hit / (blks_hit + blks_read)` | exporter | < 0.98 means `shared_buffers` is wrong for the working set |
| peak RSS of the postgres process group | node exporter | > 1 GB breaches the budget |

Acceptance evidence for P0 is a recorded run: P50/P95/P99 for the document-list read, the
document-detail read and the job-create write, at 10 and 50 concurrent requests, with the pool
and memory figures above alongside.

## 7. Related

- [`acl.md`](acl.md) — the `SET LOCAL` binding this sizing depends on
- [`../schema/indexes.md`](../schema/indexes.md) — why `work_mem` can stay at 4 MB
- [`../../infra/README.md`](../../infra/README.md) — the capacity contract
- [`../../infra/compose/README.md`](../../infra/compose/README.md) — limits on the data unit

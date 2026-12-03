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

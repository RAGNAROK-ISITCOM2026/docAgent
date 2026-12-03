# infra/backup/jobs/postgres-dump.md — consistent logical dump + WAL window

> Status: **method specified, executable not written.** `scripts/backup-run.sh` dispatches to
> `infra/backup/jobs/postgres.sh`, which does not exist; the script reports it as a missing
> prerequisite rather than running an undefined job. **[NEEDS-HOST]** to execute.

## Contract

| Field | Value |
| --- | --- |
| Scope | `postgres` — the source of truth |
| Captures | schema + data, `audit_log`, `retention_policies`, rights-request register, `erasure_register` |
| Method | consistent logical dump (`pg_dump -Fc --serializable-deferrable`) + WAL window |
| Tools | `pg_dump`, `pg_restore` (must match the server's major version, 17.x) |
| Env (names) | `DATABASE_URL` |
| Personal data | **yes** → erasure replay applies on restore |
| Size floor | 4096 B |
| Window | daily 02:10 UTC, first in the sequence |

## Why a logical dump and not a file-level copy

A file copy of a running `PGDATA` is torn unless the volume snapshot is atomic, and the VPS has
no guarantee of that. `--serializable-deferrable` waits for a snapshot that cannot see a
concurrent write anomaly, so the dump is a point-in-time consistent view without taking a lock
that blocks the API.

Cost: the wait can be long on a busy database. That is why this job runs at 02:10 and why
`BACKUP_JOB_TIMEOUT_SECONDS` (3600) is a real ceiling, not decoration.

## Memory discipline

**Stream; never buffer.** `pg_dump` writes to a pipe → zstd → `age` → file. The job's ceiling is
256 MB RSS (`../scope.md` §5); a 2 GB dump held in memory would breach the 1024 MB free-RAM
floor and OOM something the kernel chose, not something we chose.

Do not raise `pg_dump --jobs` above 2: `-Fc` with parallel jobs multiplies connections against a
server deliberately capped at 60 (`../../capacity/thresholds.md` §3).

## Verification

Required before the archive counts as taken:

1. Decrypt to a stream (never to disk).
2. `pg_restore --list` parses the archive's table of contents.
3. Table count matches `table_count` in the manifest.
4. `row_count_total` recorded for `verify-counts` (restore step 10) to compare against.

A dump that cannot be listed is **FAILED**, not "taken".

## Logging

`correlation_id`, scope, duration, archive bytes, table count, outcome. **Never** a table's
contents, a bound parameter, a connection string, or any part of `DATABASE_URL`.

## Related

- [`../scope.md`](../scope.md) · [`../encryption.md`](../encryption.md) · [`../retention.md`](../retention.md)
- [`../restore/runbook.md`](../restore/runbook.md) step 5 · [`../restore/erasure-replay.md`](../restore/erasure-replay.md)
- [`../../../packages/db/schema/overview.md`](../../../packages/db/schema/overview.md) · [`../../../packages/db/queries/pool.md`](../../../packages/db/queries/pool.md)

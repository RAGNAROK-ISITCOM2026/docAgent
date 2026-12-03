# infra/backup/jobs/tinyauth-sqlite.md — SQLite online backup, never a file copy

> Status: **method specified, executable not written.** `scripts/backup-run.sh` dispatches to
> `infra/backup/jobs/tinyauth.sh`, which does not exist. **[NEEDS-HOST]** to execute.

## Contract

| Field | Value |
| --- | --- |
| Scope | `tinyauth` |
| Captures | accounts and sessions store |
| Method | **SQLite online backup API** — never a copy of a live file |
| Tools | `sqlite3` |
| Env (names) | `TINYAUTH_DB_PATH` |
| Personal data | **yes** (accounts) → erasure replay applies on restore |
| Size floor | 1024 B |
| Window | daily 02:25 UTC |

## Why `cp` is forbidden here

A `cp` of a live SQLite database copies pages mid-transaction and may miss the `-wal` file
entirely. The result opens without error and fails `PRAGMA integrity_check` — or worse, opens
*clean* and is silently missing the most recent accounts. Nobody discovers this until the day
nobody can authenticate.

The online backup API (`sqlite3 <db> ".backup <out>"`) takes a read lock per page batch and
produces a consistent single file including WAL content. It is the only acceptable method.

**Do not** back up `-wal` and `-shm` as separate files. They are not independently meaningful,
and restoring a stale pair next to a fresh main file is corruption with extra steps.

## Memory discipline

Trivial: the database is under 50 MB (`../scope.md` §5). It still streams through zstd → `age`;
the 256 MB job ceiling is never approached.

## Verification

1. Open the restored copy.
2. `PRAGMA integrity_check` returns `ok` — any other string is **FAILED**.
3. Row counts per table match the manifest.

## Restore side effect — state it to users

Restoring this store **invalidates every session**: everyone re-authenticates. That is expected
and is listed in `docs/runbooks/02-restore-from-backup.md`. It is also the reason
`TINYAUTH_SESSION_SECRET` rotation ([`../keys.md`](../keys.md) §6) has the same user-visible
effect — plan them together rather than logging everyone out twice.

## Logging

`correlation_id`, scope, duration, archive bytes, row counts, outcome. **Never** an account
email, a username, a session token, a password hash, or `TINYAUTH_SESSION_SECRET` in any form.

## Related

- [`../scope.md`](../scope.md) · [`../encryption.md`](../encryption.md) · [`../keys.md`](../keys.md)
- [`../restore/runbook.md`](../restore/runbook.md) step 7 · [`../restore/erasure-replay.md`](../restore/erasure-replay.md)
- [`../../compose/volumes.md`](../../compose/volumes.md) — the `tinyauth-db` volume

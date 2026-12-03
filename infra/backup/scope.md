# infra/backup/scope.md — what is captured, how, when, and how big

> Status: **specified, never executed.** No archive has ever been produced. Every size below is
> an *estimate* derived from `../capacity/budget.md`, not a measurement.
>
> This file is the authority `scripts/backup-run.sh` requires (`REQUIRED_DOCS`, `:135-141`).
> The script's own scope tables (`:42-118`) are the executable restatement of this document;
> if the two disagree, that is a defect, not a choice.

## 1. Scopes

Five scopes. The scope name is the CLI value: `backup-run.sh --scope postgres|objects|tinyauth|qdrant|config|all`.

| Scope | Store | What is captured | Method | Personal data | Optional |
| --- | --- | --- | --- | --- | --- |
| `postgres` | PostgreSQL — source of truth | schema+data, audit log, retention policies, rights-request register | consistent logical dump + WAL window | **yes** | no |
| `objects` | VersityGW POSIX volume | originals, rendered pages, OCR artifacts, snapshots, exports | volume snapshot or verified file-level sync | **yes** | no |
| `tinyauth` | Tinyauth SQLite | accounts and sessions store | SQLite online backup API — **never** a copy of a live file | **yes** | no |
| `qdrant` | Qdrant collections | collections, points, payload filters | snapshot API | **yes — vectors are personal data** | yes (`qdrant` profile) |
| `config` | Configuration bundle | compose files, collector config, log allowlist, tool allowlist, `pins.lock` | versioned bundle | no | no |

A scope whose `Personal data` column is `yes` is subject to the **erasure replay** on restore
([`restore/erasure-replay.md`](restore/erasure-replay.md)). `config` is the only scope exempt,
and it is exempt because it carries no subject data — not because replay is inconvenient.

## 2. Deliberately not backed up

| Store | Why not |
| --- | --- |
| Redis | Cache-only and rebuildable. Restoring a cache would re-serve pre-incident ACL decisions — a restored cache is an inter-tenant leak waiting to happen. |
| RabbitMQ in-flight messages | References only, never content. The API re-publishes. |
| LangGraph checkpoints past 7 days | Their retention entry expires them; backing them up would outlive their own retention. |
| Container scratch `tmpfs` | Dies with the job by design (`../compose/volumes.md`). |

Each row is a decision with a reason. "We forgot" is not on this list, and adding a store here
requires the same review as adding one to section 1.

## 3. Verification — how each archive is re-read

**An unverified archive is not a backup.** `backup-run.sh` re-reads every archive it produces
through that format's own reader and reports `FAILED`, never "taken", when it cannot.

| Scope | Verification | Minimum plausible size (anomaly floor) |
| --- | --- | --- |
| `postgres` | decrypt to stream, `pg_restore --list`, compare table count to manifest | 4096 B |
| `objects` | object count + per-object checksum against the manifest | 1024 B |
| `tinyauth` | open the restored copy, `PRAGMA integrity_check`, compare row counts | 1024 B |
| `qdrant` | snapshot manifest parse, compare point count per collection | 1024 B |
| `config` | tar listing, compose config render, `pins.lock` digest match | 1024 B |

The size column is a **floor for the archive-size anomaly alert**, not a target. An archive at
the floor is suspicious; an archive below it is a failure. The alert is defined in
[`../observability/prometheus/rules/vps.rules.yaml`](../observability/prometheus/rules/vps.rules.yaml).

## 4. Schedule

| Scope | Frequency | Window (UTC) | Rationale |
| --- | --- | --- | --- |
| `postgres` | daily | 02:10 | Smallest and most valuable. First, so a failure leaves time to retry. |
| `tinyauth` | daily | 02:25 | Tiny; sequenced after postgres to avoid two writers at once. |
| `config` | daily | 02:30 | Cheap; a config bundle without its matching data archive is useless. |
| `objects` | daily (incremental), weekly full | 02:40 | Largest component, longest run. Last, so it cannot delay the others. |
| `qdrant` | daily **only when the `qdrant` profile is enabled** | 03:30 | Off by default. Rebuildable by reindexing, so lowest priority. |

**Jobs are strictly sequential.** Concurrency is 1 across all scopes. Two archive jobs running
together would compete with `api` for CPU and with the page cache for the >= 1 GB free-RAM floor,
and the whole point of a 02:10 window is that it is off-peak. Per-job ceiling
`BACKUP_JOB_TIMEOUT_SECONDS` (default 3600), verification ceiling
`BACKUP_VERIFY_TIMEOUT_SECONDS` (default 900).

**Missed schedule is an alert.** Silence is treated as failure
(`../observability/prometheus/rules/vps.rules.yaml`, `DocAgentBackupMissed`).

## 5. Size estimates and the staging budget

Derived from `../capacity/budget.md`; **no archive has been measured.**

| Scope | Estimated raw | Estimated compressed+encrypted | Basis |
| --- | --- | --- | --- |
| `postgres` | 500 MB – 2 GB | 150 – 600 MB | 1 GB `mem_limit`, audit log 12-month retention, `run_events` the growth driver |
| `objects` | 5 – 50 GB | 5 – 50 GB (already-compressed media; assume no gain) | tenant quota 50 MB/document × page caps |
| `tinyauth` | < 50 MB | < 20 MB | accounts and sessions only |
| `qdrant` | 0, or 200 MB – 1 GB | 100 – 500 MB | one embedding profile, benchmarked corpus only |
| `config` | < 5 MB | < 2 MB | text files |

**Staging is outside the repository and outside the data volume.** `BACKUP_STAGING_DIR`
(default `/var/lib/docagent/backup/staging`); `backup-run.sh` refuses a staging directory inside
the working tree (`gate_staging`). Keep at least **2× the largest single archive** free on the
staging filesystem — a backup that fills the disk it stages on is an outage caused by the backup.

**Memory and CPU budget.** Backup jobs have **no row in `../capacity/budget.md`** because they
are transient and run in the 02:10–03:30 window, not steady state. They borrow headroom, and the
contract is explicit: a job must stay under **256 MB RSS** and **0.5 CPU**, stream rather than
buffer (`pg_dump` to a pipe, `rsync` file-at-a-time, never a whole archive in memory), and must
never push free system RAM below the **1024 MB floor**. If a job cannot meet that, lower its
concurrency or chunk it — do not raise the ceiling.

## 6. Destination

Off-VPS from day one. `BACKUP_DESTINATION_URL` must be `https` or `ssh`, must not resolve to a
loopback, private or metadata address, and must carry no embedded credential
(`backup-run.sh:420-451`). **A backup on the same volume as the data is not a backup.**

Pushing a single archive off-VPS is gated on all four of `OFFVPS_DPA_SIGNED`, `OFFVPS_REGION`,
`OFFVPS_ENCRYPTION_VERIFIED`, `OFFVPS_ERASURE_PROVEN` being recorded
([`../observability/offvps-checklist.md`](../observability/offvps-checklist.md)). Fail closed: no
checklist, no transfer.

## 7. Logging

Each run emits one structured line and one metric per scope: `correlation_id`, scope, duration,
archive size, outcome. **Never** a filename, an object key, a tenant document identifier, a
subject identifier, or any key material. Fields are constrained by
[`../observability/allowlist.json`](../observability/allowlist.json).

## 8. Related

- [`README.md`](README.md) — scope rules and the erasure replay requirement
- [`encryption.md`](encryption.md) · [`keys.md`](keys.md) · [`retention.md`](retention.md)
- [`restore/runbook.md`](restore/runbook.md) · [`restore/erasure-replay.md`](restore/erasure-replay.md)
- [`jobs/postgres-dump.md`](jobs/postgres-dump.md) · [`jobs/versity-volume.md`](jobs/versity-volume.md) · [`jobs/tinyauth-sqlite.md`](jobs/tinyauth-sqlite.md) · [`jobs/qdrant-snapshot.md`](jobs/qdrant-snapshot.md) · [`jobs/config-bundle.md`](jobs/config-bundle.md)
- [`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) — the backups row
- [`../../docs/runbooks/02-restore-from-backup.md`](../../docs/runbooks/02-restore-from-backup.md)

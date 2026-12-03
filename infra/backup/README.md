# infra/backup — Backups, restore drills and the erasure replay rule

> Deployment unit: data (backed up) / n-a (procedure)
> Spec sections: 08A-F, 08A-G, 09, 11, 14
> Phase: P0 (scope, encryption, off-VPS destination, first restore tested), P3 (periodic drills)

## 1. Responsibility

This folder defines what is backed up, how it is encrypted, where it goes, how long it is kept,
and — the part that is easy to forget — how a restored backup is reconciled with erasure requests
that happened after the backup was taken. A backup that resurrects erased personal data is a
breach, so the erasure register is kept separately and **replayed against any backup before it is
returned to service**.

**Owns**
- Backup scope per store and the schedule.
- Backup encryption with a key distinct from the production key, and key custody rules.
- Off-VPS destination and the 30-day rolling retention.
- Restore procedures and the restore-drill record.
- The erasure-replay procedure.

**Does not own**
- The erasure register itself and rights-request state — `db/` and the Privacy Service.
- Volume-level encryption at rest for live data — `infra/compose/` volumes on the encrypted disk.
- The off-VPS hosting gate wording — `infra/observability/README.md`.

## 2. Planned structure

```
infra/backup/
  README.md                   # this file
  scope.md              [x]   # store -> what is captured, method, schedule, size estimate
  jobs/
    postgres-dump.md    [x]   # consistent logical dump + WAL window, verified exit code
    versity-volume.md   [x]   # POSIX volume snapshot/sync of the VersityGW data tree
    tinyauth-sqlite.md  [x]   # SQLite online backup, not a file copy of a live DB
    qdrant-snapshot.md  [x]   # only when the qdrant profile is enabled
    config-bundle.md    [x]   # compose files, collector config, allowlist, pins.lock
    _common.sh          [x]   # shared 5-verb contract, age envelope, manifest allowlist
    postgres.sh         [x]   # EXECUTABLE dispatched by scripts/backup-run.sh
    objects.sh          [x]   # EXECUTABLE
    tinyauth.sh         [x]   # EXECUTABLE
    qdrant.sh           [x]   # EXECUTABLE (qdrant profile only)
    config.sh           [x]   # EXECUTABLE
  encryption.md         [x]   # algorithm, key distinct from production, envelope format
  keys.md               [x]   # custody, rotation schedule, access list, break-glass procedure
  retention.md          [x]   # 30-day rolling window, expiry job, verification of expiry
  restore/
    runbook.md          [x]   # ordered restore steps per store, with stop conditions
    erasure-replay.md   [x]   # MANDATORY step before a restored store serves traffic
    drill-log.md        [x]   # date, operator, scope, duration, outcome, defects found
    verify-counts.sh    [x]   # EXECUTABLE for restore step 10
    erasure-replay.sh   [~]   # EXECUTABLE: fetch+probe implemented; replay/verify REFUSE
```

`[x]` exists · `[~]` partially implemented · `[ ]` not written. **The `.md` files are method
contracts; the `.sh` files are what the scripts actually call.** `scripts/backup-run.sh` (`gate_job_scripts`) and
`scripts/restore-drill.sh:134-146` (`STEP_IMPL`) dispatch to the seven executables above. None
exists, so both scripts report them as **missing prerequisites** rather than running an undefined
job or passing without them — the intended fail-closed state. Writing them is file work, not a
host problem; *executing* them is **[NEEDS-HOST]**.

## 3. Interfaces & contracts

**What is backed up.**

| Store | Captured | Method | Notes |
| --- | --- | --- | --- |
| PostgreSQL | Full schema and data — source of truth | Consistent logical dump + WAL window | Includes audit log, retention policy and the rights-request register |
| VersityGW POSIX volume | Originals, rendered pages, OCR artifacts, snapshots, exports | Volume snapshot or verified file-level sync | Largest component; **single volume = single point of failure** |
| Tinyauth SQLite | Accounts and sessions store | SQLite online backup API | Never a raw copy of a live file |
| Qdrant *(when enabled)* | Collections, points, payload filters | Snapshot API | Vectors are personal data; same rules as documents |
| Configuration | Compose files, collector config, log allowlist, image digest pins, alert rules | Versioned bundle | Needed to rebuild the stack, not only the data |

Not backed up: Redis (cache-only, rebuildable), in-flight RabbitMQ messages (references only;
re-published by the API), LangGraph checkpoints older than their 7-day retention, container
scratch tmpfs.

**Inbound** — a scheduled job in the data unit reads each store through its own backup method.

**Outbound** — encrypted archives are pushed to the **off-VPS destination** over TLS. The backup
job's egress allowlist contains that destination and nothing else.

**Events** — each run emits a metric and a structured log line with `correlation_id`, store name,
duration, archive size and outcome. A failed or skipped backup raises an alert; silence is
treated as failure.

## 4. Implementation plan

### P0
- [x] Write `scope.md` with one row per store, its method, schedule and size estimate.
- [x] Implement the PostgreSQL, VersityGW volume, Tinyauth SQLite, Qdrant and configuration
      backup jobs (`jobs/*.sh`, 2026-12-03). **Written, never executed against a real store.**
      Each answers the five verbs its callers use — `run`, `verify`, `probe` (scripts/backup-run.sh)
      plus `restore` and, for postgres, `probe-restore-target` (scripts/restore-drill.sh). The
      `age` binary is absent from the dev box and is still unpinned in `../docker/pins.lock`, so
      `run` currently fails closed with `required tool(s) absent: age` and writes nothing —
      verified, and the correct state.
- [ ] Encrypt every archive with a key **distinct from the production encryption key**; record the
      algorithm and envelope format in `encryption.md`.
- [ ] Store keys **outside the repository and outside the database**, with documented rotation and
      a restricted, reviewed access list (`keys.md`); add a break-glass procedure with two-person
      control.
- [ ] Configure the off-VPS destination and complete the off-VPS activation gate (signed DPA,
      documented and validated region, encryption, restricted access, proven erasure) before the
      first real backup leaves the VPS.
- [ ] Set 30-day rolling retention and an expiry job; verify expiry actually deletes, with evidence.
- [x] Write `restore/runbook.md` and `restore/erasure-replay.md`.
- [ ] **Execute the first full restore drill in P0** on a clean target, with the erasure replay
      step included, and record it in `drill-log.md`. Until this passes, the platform does not
      accept real documents.
- [ ] Alert on backup failure, archive-size anomaly and missed schedule.

### P1
- [ ] Measure and record restore duration per store; publish it as the recovery objective.
- [ ] Add a restore-verification step that checks row counts, object counts and checksums.

### P2
- [ ] Add the Qdrant snapshot job behind the `qdrant` profile; verify point deletion survives a
      restore plus erasure replay.

### P3
- [ ] Schedule periodic restore exercises; each one is logged in `drill-log.md` with defects found.
- [ ] Rehearse a partial restore (one tenant, one document set) without a full rollback.

## 5. Rules & constraints

- **Backups are encrypted at rest with a key distinct from the production key.** Compromising the
  live disk key must not open the backups.
- **Keys live outside the repository and outside the database**, with documented rotation and
  restricted access. No key in an environment file committed to git, no key in a table.
- **The destination is off-VPS.** A backup on the same volume as the data is not a backup.
- **30-day rolling retention**, matching the spec's retention table. No indefinite archive, no
  "just in case" copy kept outside the register.
- **A single VersityGW volume is a single point of failure.** The gateway is stateless; the POSIX
  volume is not. Losing it loses originals, OCR artifacts, snapshots and exports. Backup and
  restore of this volume are tested, not assumed, and this limitation is stated plainly in the
  operator doc — the MVP profile is not high availability.
- **Restore drills are tested, not planned.** A restore procedure with no dated drill entry is
  treated as broken. The first restore is tested in P0.
- **Critical privacy rule — erasure replay.** The erasure register is kept **separately** from the
  backups (it must survive a restore of the very data it describes). Before any restored store is
  returned to service, every erasure recorded since the backup timestamp is **replayed** against
  it: documents, versions, Document IR, findings, approvals, objects, vectors, cache keys,
  checkpoints and pseudonymized audit entries. Only after the replay completes and is verified
  does the store accept traffic. If the replay cannot complete, the restore is incomplete, access
  stays blocked and an alert is raised — never "restored" without proof, never "erased" without
  proof.
- Erasure steps are idempotent and re-runnable; a legal obligation to retain suspends an erasure,
  with recorded reason and date.
- Backups never travel to a destination whose region, DPA and erasure capability are undocumented.
- Restore output is treated as production data: same ACL, same tenant isolation, same encryption,
  same logging prohibition. No test tenant reading restored real data.
- No backup or restore command runs destructively without an explicit confirmation flag
  (see `scripts/`).

## 6. Definition of Done

- [ ] Backup and restore contracts documented and versioned, including the recovery objective.
- [ ] Tests: backup job integration test, archive-decrypt test, restore drill, erasure-replay
      test, retention-expiry verification, key-rotation rehearsal.
- [ ] Job logs carry `correlation_id` and contain no personal data, no filenames, no key material.
- [ ] Time, memory, retry and size limits defined for every backup job.
- [ ] Metrics and acceptance evidence: last successful backup per store, restore duration,
      drill-log entry signed off.
- [ ] Operator doc and rollback procedure available; break-glass procedure rehearsed.
- [ ] Retention and erasure tables in `db/` list every backup store and the replay requirement.

## 7. Related

- [`../README.md`](../README.md) — capacity contract, move-off-VPS rule
- [`../compose/README.md`](../compose/README.md) — named volumes and the data unit
- [`../observability/README.md`](../observability/README.md) — off-VPS activation gate, alerts
- [`../../db/README.md`](../../db/README.md) — erasure register, retention policy tables
- [`../../scripts/README.md`](../../scripts/README.md) — backup and restore drill scripts
- Spec: 08A-F (retention), 08A-G (erasure across all stores), 09 (encryption), 11 (VPS), 14 (DoD)

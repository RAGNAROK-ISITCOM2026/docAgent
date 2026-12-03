# infra/backup/restore/runbook.md — ordered restore steps, with stop conditions

> Status: **specified, never executed.** No restore has ever been run and
> [`drill-log.md`](drill-log.md) holds no entry. Required by `scripts/backup-run.sh`
> (`REQUIRED_DOCS`, `:139`).
>
> **A restore procedure with no dated drill entry is treated as broken.** Until the first drill
> passes, the platform does not accept real documents (`../README.md` §5).
>
> This file is the *step contract*. The operator-facing incident procedure is
> [`../../../docs/runbooks/02-restore-from-backup.md`](../../../docs/runbooks/02-restore-from-backup.md);
> the executable is `scripts/restore-drill.sh`. All three must agree.

## 1. Two rules that shape every step

1. **A restore never runs over live data.** `--target production` is refused outright, and every
   restore target is proven distinct from its live counterpart before a byte is written.
2. **A restored backup can resurrect erased data.** The erasure register — kept *separately* from
   the archives — is replayed against the restored copy and the replay is **verified** before the
   copy serves traffic. Without that verification the drill is FAILED, not passed.

## 2. Target isolation

`restore-drill.sh` refuses to run unless each variable is set **and different from** its live
counterpart. Values are compared, never printed.

| Isolated target | Live counterpart |
| --- | --- |
| `RESTORE_TARGET_DATABASE_URL` | `DATABASE_URL` |
| `RESTORE_TARGET_OBJECT_ROOT` | `VGW_DATA_ROOT` |
| `RESTORE_TARGET_TINYAUTH_DB_PATH` | `TINYAUTH_DB_PATH` |
| `RESTORE_TARGET_QDRANT_URL` | `QDRANT_URL` |

Plus `RESTORE_TARGET_ACCESS_BLOCKED` must be `true` before any write.

**Why a name check is not enough:** two different variable names can point at the same database.
The DSN distinctness check exists because "it is called `restore_`" is not isolation.

## 3. The sixteen steps

Order is fixed. `mandatory=yes` means the drill fails if the step does not pass; `profile` means
the step applies only when the `qdrant` profile is enabled. **There is no flag that skips a
mandatory step.**

| # | Step | Action | Verified by | Mand. |
| --- | --- | --- | --- | --- |
| 1 | `preflight-isolation` | prove every restore target differs from its live counterpart | target name pattern, forbidden list, DSN distinctness | yes |
| 2 | `archive-select` | choose the archive set by `--archive-set` or `--as-of` | one archive per scope, manifest present, timestamp recorded | yes |
| 3 | `archive-integrity` | recompute sha256 of every archive against its sidecar | checksum match; **a mismatch stops the drill** | yes |
| 4 | `access-block` | assert the isolated target serves no traffic | `RESTORE_TARGET_ACCESS_BLOCKED` is true before any write | yes |
| 5 | `restore-postgres` | `pg_restore` the decrypted dump into the isolated database | exit 0 and the expected table count | yes |
| 6 | `restore-objects` | sync the object tree into the isolated object root | object count and per-object checksum match the manifest | yes |
| 7 | `restore-tinyauth` | restore the SQLite accounts store into the isolated path | `PRAGMA integrity_check` returns ok; row counts match | yes |
| 8 | `restore-qdrant` | load the collection snapshots into the isolated Qdrant | point count per collection matches the snapshot manifest | profile |
| 9 | `restore-config` | unpack the configuration bundle into a scratch tree | compose render succeeds and `pins.lock` digests match | yes |
| 10 | `verify-counts` | compare row, object and point counts to the backup manifest | every count equals the manifest; **a drift is a defect** | yes |
| 11 | `erasure-register-fetch` | read register entries at or after the archive time | register reachable, entry count recorded, no gap | yes |
| 12 | `erasure-replay` | replay every fetched erasure against the restored copy | each step reports done; steps are idempotent | yes |
| 13 | `erasure-replay-verify` | re-query every erasure target for residual traces | **zero residual traces across every target** | yes |
| 14 | `tenant-isolation-check` | run the inter-tenant leak test against the restored copy | no cross-tenant read, retrieval, export or approval | yes |
| 15 | `access-release` | release the access block | **refused while any verification is outstanding** | yes |
| 16 | `drill-record` | append the dated entry to the drill log | entry appended with duration, scope and results | yes |

Steps 11–13 are [`erasure-replay.md`](erasure-replay.md). Step 14 reuses
`scripts/tenant-leak-test.sh` (`target-only` calling convention).

## 4. Stop conditions — where the procedure halts, and why

| At step | Condition | Action |
| --- | --- | --- |
| 1 | a target equals its live counterpart, or is unset | **STOP.** Do not continue. A restore over live data is unrecoverable. |
| 2 | no archive set listed | **STOP.** This is a data-loss incident, not a restore. Escalate. |
| 3 | checksum mismatch | **STOP.** Try the previous archive set. Never restore an archive that failed integrity — a tampered archive restored into a live-shaped target is worse than no restore. |
| 4 | access block not confirmed | **STOP** before any write. |
| 5–9 | a restore command fails | STOP that scope; do not proceed to 10. A partial restore reported as complete is the failure mode this ordering exists to prevent. |
| 10 | counts drift from the manifest | STOP. Record the drift as a defect. Proceeding would replay erasures against an incomplete dataset and then declare it clean. |
| 11 | register unreachable or entry count unknown | **STOP.** Unknown outstanding erasures is not zero. |
| 12 | a replay step cannot complete | **STOP.** Access stays blocked, alert raised, rights requests stay open. |
| 13 | any residual count > 0, or any target unverifiable | **STOP. Drill FAILED.** Absence of proof is a failure. |
| 14 | any cross-tenant access succeeds | **STOP.** Restored copy is quarantined, not released. |
| 15 | any verification outstanding | release is **refused** by the script, not by the operator's judgement. |

**Nothing about an emergency relaxes steps 11–13.** Break-glass
([`../keys.md`](../keys.md) §5) opens a key; it does not suspend a subject's erasure.

## 5. Per-step timeouts and the recovery objective

`RESTORE_STEP_TIMEOUT_SECONDS` (default 3600) applies per step. A step that times out is a
**failed** step, never a skipped one.

Restore duration per store is the **recovery objective**, and it is **unmeasured** — P1 of
`../README.md` §4. No RTO is published here, because publishing an unmeasured RTO is worse than
publishing none: the blank is visible, a guess is not. The first drill fills
[`drill-log.md`](drill-log.md); the objective is derived from it. **[NEEDS-HOST]**

## 6. Memory and CPU during a restore

A restore is not in the steady-state table (`../../capacity/budget.md` §2). Contract:

- Run restores in a **maintenance window** with `worker-ocr` and `worker-agent` stopped. The OCR
  worker's 1536m is the headroom a restore needs.
- `pg_restore` streams; do not raise `--jobs` above **2** on 4 vCPU, or the restore competes with
  the API plane it is meant to bring back.
- Keep the **1024 MB free-RAM floor**. A restore that OOMs the host mid-replay leaves a
  half-replayed target — which step 13 will correctly refuse to release, but the cleanup is
  manual.
- The isolated target needs disk for a **second full copy** of the data. Confirm free space
  before step 5; the single VersityGW volume is the constraint.

## 7. After the drill

1. `drill-record` appends to [`drill-log.md`](drill-log.md): date, operator, scope, duration,
   outcome, defects.
2. Defects become issues. A drill that found nothing on a never-before-run procedure should
   itself be suspicious.
3. Update the recovery objective in §5 from the measured duration.
4. **Destroy the isolated target**, including its object tree. A restored copy left running is an
   unmonitored, unpatched duplicate of production data with its own ACL surface.

## 8. What is NOT claimed

- No restore, drill, or erasure replay has ever been executed. **[NEEDS-HOST]**
- `infra/backup/jobs/*.sh`, `restore/verify-counts.sh` and `restore/erasure-replay.sh` — the
  executables steps 5–13 bind to (`restore-drill.sh:134-146`) — **do not exist**. The drill
  reports them as missing prerequisites rather than passing without them.
- No recovery objective is published, because none is measured.

## 9. Related

- [`erasure-replay.md`](erasure-replay.md) — steps 11-13 · [`drill-log.md`](drill-log.md) — the evidence
- [`../scope.md`](../scope.md) · [`../encryption.md`](../encryption.md) · [`../keys.md`](../keys.md) · [`../retention.md`](../retention.md)
- [`../../../docs/runbooks/02-restore-from-backup.md`](../../../docs/runbooks/02-restore-from-backup.md) — the incident procedure
- [`../../../docs/runbooks/08-suspected-cross-tenant-leak.md`](../../../docs/runbooks/08-suspected-cross-tenant-leak.md) — if step 14 fails

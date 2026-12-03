# 02 - Restore from backup, with the erasure replay
Status: untested
Severity: SEV1

> Deployment unit: data (postgres, versitygw, tinyauth, qdrant) + config
> Spec sections: 08A-F, 08A-G, 09, 11
> Phase: P0

**State: written, never executed. No backup has ever been taken and no restore has ever been
run.** `infra/backup/restore/drill-log.md` does not exist yet, and `infra/backup/` currently holds
only its `README.md` — the per-store job documents and `restore/erasure-replay.md` are *planned*.
A restore procedure with no dated drill entry is treated as **broken**: per `infra/backup/`, the
first full drill must pass in P0 before the platform accepts real documents.

**The rule that makes this runbook different from a generic restore: a restore can resurrect
personal data that a subject asked to have erased.** Backups cannot be edited in place, so the
erasure register is kept *separately* from the archives and **replayed against the restored copy
before that copy serves any traffic**. A restore without a verified replay is a breach, not a
recovery.

## Symptoms

- PostgreSQL will not start, or data is corrupt / logically wrong after an incident.
- The single VersityGW POSIX volume is lost or damaged. It is a **single point of failure**: it
  holds originals, rendered pages, OCR artefacts, snapshots and exports.
- Tinyauth's SQLite accounts/sessions store is damaged; nobody can authenticate.
- A **non-backward-compatible migration has been applied**, so image rollback in
  [`01-deploy-and-rollback.md`](01-deploy-and-rollback.md) can no longer help.
- A scheduled restore **drill** is due (the P0 gate, or the P3 periodic exercise).

## Impact

| Scope | What a restore costs |
| --- | --- |
| `postgres` | The source of truth. Everything written since the archive timestamp is **lost**: documents rows, versions, jobs, runs, audit entries, rights requests. |
| `versitygw` volume | Objects written since the archive are lost. Largest component; expect the longest restore time. |
| `tinyauth` | Sessions are invalidated; everyone re-authenticates. |
| `qdrant` *(optional)* | Rebuildable by reindexing — but only for documents whose RAG the tenant enabled. Never the source of truth for ACL or versions. |
| `redis` | **Not backed up and must not be.** Cache-only; it rebuilds. Restoring a cache would re-serve pre-incident ACL decisions. |
| `rabbitmq` in-flight | Not backed up. Messages are references only; the API re-publishes. |

This profile is **not high availability**: no redundancy, no failover, no quorum. A restore is an
outage with data loss bounded by the archive age, not a transparent failover. Say that to the
tenant; do not let a dashboard imply otherwise.

## Checks

Read-only and ordered. Do not touch an archive before step 6.

1. **Read the procedure before running it.** This prints the ordered step catalogue and the
   erasure targets. It asserts nothing and changes nothing.
   ```
   scripts/restore-drill.sh --list-steps --json
   scripts/restore-drill.sh --help
   ```
   The sixteen steps are fixed, and three of them are the privacy gate:
   `preflight-isolation`, `archive-select`, `archive-integrity`, `access-block`,
   `restore-postgres`, `restore-objects`, `restore-tinyauth`, `restore-qdrant`, `restore-config`,
   `verify-counts`, **`erasure-register-fetch`**, **`erasure-replay`**, **`erasure-replay-verify`**,
   `tenant-isolation-check`, `access-release`, `drill-record`.
2. **Confirm an archive set exists and what it covers.**
   ```
   scripts/backup-run.sh --list-scopes --json
   scripts/backup-run.sh --scope all --plan --json
   ```
   Scopes: `all | postgres | objects | tinyauth | qdrant | config`. If no archive set is listed,
   stop — there is nothing to restore and this is a data-loss incident, not a restore.
3. **Confirm the backup key is reachable, by NAME.** `BACKUP_KEY_REF` names a key **distinct from
   the production key**, held outside the repository and outside the database. Never print it,
   never copy it into a ticket. If custody cannot be established, escalate to the platform owner:
   an archive you cannot decrypt is not a backup.
4. **Confirm the host can hold a restore.** A restore runs the old data and the restored copy side
   by side on an 8 GB / 4 vCPU host that already commits 6592m.
   ```
   scripts/vps-capacity-probe.sh --json
   df -h /var/lib/docker
   ```
5. **Confirm the migration state you are restoring *into*.** Restoring an older dump under a newer
   schema is its own incident.
   ```
   scripts/migrate-check.sh --json --offline
   ```
6. **Dry-run the restore against the isolated target.** No data moves.
   ```
   scripts/restore-drill.sh --target <isolated-name> --plan --json
   ```
   `--target production` is **refused outright**, and so is any name that looks like production.
   That refusal is deliberate: there is no scripted path that restores over live production data.
   A production restore is a manual, two-person procedure driven by the step list in check 1 — and
   `infra/backup/restore/runbook.md` must be written before it is attempted.

## Actions

Smallest reversible step first. Steps A-C are reversible; D onwards is not.

### A. Block access before anything is restored (fail closed)

`access-block` exists so that no tenant reads a half-restored, not-yet-replayed copy. Block first,
restore second. Expected observation: reads, retrieval, export and approval are refused for the
scope being restored.

### B. Verify the archive before trusting it

`archive-integrity` checks the `sha256` sidecar and the manifest; the `postgres` verification
decrypts to a stream and runs `pg_restore --list`, comparing the table count to the manifest. An
archive that fails here is **not** a candidate: pick another set with `--archive-set <id>` or
`--as-of <ts>` and record that you did.

### C. Restore onto an isolated target first

```
scripts/restore-drill.sh --target <isolated-name> --operator <role-label> --scope all --yes \
  --archive-set <id> --correlation-id <id>
```

Without **both** `--yes` and a named `--target` the script prints the plan and exits non-zero.
Add `--include-qdrant` only when the `qdrant` profile is actually in use — and remember from
`infra/capacity/budget.md` that base + `qdrant` commits 7360m and **violates the 1024m floor**, so
a restore that quietly enables Qdrant on the production host breaks the capacity contract.
Expected observation: every step up to `verify-counts` reports pass, with row counts and object
counts compared against the manifest.

### D. Replay the erasure register — mandatory, not optional

`erasure-register-fetch` reads the register, which is stored **separately from the archives** so
that it survives a restore of the very data it describes. `erasure-replay` then re-applies every
erasure recorded **since the archive timestamp**, for every row whose `backup_replay_required` is
true, across all fifteen stores in [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md):
`postgres`, `postgres-audit`, `objects-documents`, `objects-quarantine`, `objects-exports`,
`qdrant`, `redis`, `rabbitmq`, `checkpoints`, `worker-temp`, `logs-traces`, `identity`, `backups`,
`provider`, `exported-copies`.

`erasure-replay-verify` then re-runs **every** verification query in that register over the
restored copy. Each query returns a **count**, never content — a proof that quoted the data it
checked would itself be a leak. Expected observation: **0 for every query.**

Erasure steps are idempotent and re-runnable, so a partial replay can simply be run again. A
legal obligation to retain suspends an individual erasure, with the reason and date recorded —
that is a recorded exception, not a failed step.

### E. Prove isolation, then release

`tenant-isolation-check` runs before `access-release`. Restored output is production data: same
ACL, same tenant isolation, same encryption, same logging prohibition. No test tenant reads
restored real data. Then:

```
scripts/tenant-leak-test.sh --target <isolated-name> --yes --json
scripts/erasure-e2e-test.sh --target <isolated-name> --yes --json
scripts/smoke-test.sh --json
```

Only then does `access-release` run, and `drill-record` appends the entry — date, operator label,
scope, **measured duration**, outcome, defects found — to `infra/backup/restore/drill-log.md`.
Record the duration: it is the recovery objective, and until it is measured there is none.

## Rollback

| Step | How to undo |
| --- | --- |
| A | Release the access block. Only do this if you abandon the restore entirely. |
| B | Nothing changed; pick another archive set. |
| C | Destroy the isolated target and start again. The live stack was never touched. |
| D | Re-run the replay; it is idempotent. A replay cannot be "undone" and must not be. |
| E | If a leak or erasure test fails, **do not release access.** Go back to D, or abandon. |

**Point of no return: `access-release`.** Two things become irreversible there.

1. Once the restored copy serves traffic, any data the replay missed has been **read again** —
   that is a personal-data exposure and becomes [`11-data-breach-response.md`](11-data-breach-response.md),
   not a restore defect.
2. Once production has been overwritten by a restored copy, everything written after the archive
   timestamp is gone for good.

A secondary point of no return sits earlier: **restoring `postgres` over a live production
volume.** Before that, the live data still exists and you can abandon. After it, you cannot.

Never release access to shorten an outage. An unverified replay stays blocked.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| No archive set exists, or none decrypts | platform owner + DPO, SEV1 | scope, `BACKUP_KEY_REF` custody status (by NAME), last successful backup metric |
| `erasure-replay` cannot complete on any store | DPO, SEV1 — keep access blocked | the store name, the request ids, the verification counts, the `correlation_id` |
| `erasure-replay-verify` returns non-zero for any query | DPO, SEV1 | treat as resurrection of erased data: [`11-data-breach-response.md`](11-data-breach-response.md) |
| `tenant-isolation-check` fails on the restored copy | security + DPO, SEV1 | [`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md) |
| Restore duration exceeds the agreed objective | platform owner | measured duration; it becomes a capacity input for `../architecture/09-capacity-model.md` (not written yet) |
| The incompatible migration that forced the restore | database owner | migration id, `scripts/migrate-check.sh --json`, archive timestamp |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- The `correlation_id` of the restore, the archive set id, and the archive timestamp.
- `scripts/restore-drill.sh --json` result: per-step outcome and **duration per step**.
- Manifest comparison from `verify-counts`: row counts and object counts, as numbers.
- The erasure register snapshot used for the replay — **request ids and store names only** — and
  the `erasure-replay-verify` counts (all zero).
- `tenant-leak-test`, `erasure-e2e-test` and `smoke-test` JSON results.
- The drill-log entry: date, operator **role label**, scope, duration, outcome, defects.
- Who authorised the restore, and the data-loss window communicated to each affected tenant.

Retention: the drill log is kept for the life of the platform; the incident record 12 months;
erasure-replay proofs follow the `erasure_register` retention (36 months after `verified_at`).
**Identifiers and counts only** — no document content, no excerpt, no filename, no email, no key
value. Not even "to show the restore worked".

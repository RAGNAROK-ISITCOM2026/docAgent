# infra/backup/retention.md — 30-day rolling window, expiry, and proof of deletion

> Status: **specified, never executed.** No archive exists, so nothing has expired and no
> expiry has been verified. Required by `scripts/backup-run.sh` (`REQUIRED_DOCS`, `:138`).
>
> This file must agree with the `Backups` row in
> [`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) (`:77`). If they disagree, the
> database table wins and this file is the defect.

## 1. The window

**30-day rolling retention for every scope.** No indefinite archive, no "just in case" copy, no
archive outside the register.

| Scope | Daily archives kept | Weekly fulls kept | Effective horizon |
| --- | --- | --- | --- |
| `postgres` | 30 | — | 30 days |
| `tinyauth` | 30 | — | 30 days |
| `config` | 30 | — | 30 days |
| `objects` | 30 incrementals | 4 fulls | 30 days (a full plus its chain) |
| `qdrant` | 30, only while the profile is on | — | 30 days |

**Why 30 and not 90.** Three reasons, in order: the spec's retention table says 30; every archive
holds personal data, and a longer window is a larger breach surface for no stated purpose; and
the longer the window, the longer the erasure replay backlog an archive carries
([`restore/erasure-replay.md`](restore/erasure-replay.md)). Retention is a privacy decision
before it is a storage decision.

### The one dependency that is longer, on purpose

`erasure_register` is retained **36 months** (`../../packages/db/schema/retention.md:52`), and the comment
there is load-bearing: *"must outlive the backup rotation it is replayed against."* The register
has to survive longer than the archives it is replayed into, or a restore could resurrect data
whose erasure record had itself expired. **Never shorten the register below the backup window.**

Likewise, a retiring backup key is kept for **the retention window + 7 days**
([`keys.md`](keys.md) §6) — destroy it sooner and in-window archives become unrestorable.

## 2. Expiry

An expiry pass runs **daily at 04:10 UTC**, after the last backup window closes (`scope.md` §4).

Order of operations, and it matters:

1. **Verify the newest archive set first.** Expiry never deletes anything if the most recent
   archive set is missing or failed verification. Deleting old archives while the new one is
   broken is how a backup system produces zero backups.
2. Enumerate archives at the destination older than 30 days.
3. For each, delete the ciphertext, its `.sha256` sidecar and its manifest entry — **all three**.
   A sidecar or manifest row surviving its archive is a dangling reference that makes a future
   integrity check fail for the wrong reason.
4. Re-enumerate and **confirm absence** (§3).
5. Record the pass: count expired, count confirmed absent, bytes reclaimed, duration.

**Expiry is never destructive-by-default from a script invocation.** It requires the explicit
confirmation flag convention used across `scripts/` (`--yes` plus a named `--target`), and it
refuses a production target without that pair.

## 3. Verifying that expiry actually deleted — the proof, not the claim

The plan item is *"verify expiry actually deletes, with evidence."* A delete API returning 200 is
a claim. The evidence is a **re-read that fails**.

Per expired archive, all three checks must hold:

| Check | Method | Pass condition |
| --- | --- | --- |
| Ciphertext absent | `HEAD` the object / `stat` the path at the destination | 404 / `ENOENT` |
| Sidecar absent | same, for `<archive>.sha256` | 404 / `ENOENT` |
| Not listable | enumerate the destination prefix for the run id | zero entries |

Count-only result, recorded as:

```
expiry_pass{date, archives_expected_expired, archives_confirmed_absent, residual_count, bytes_reclaimed, duration_seconds}
```

**`residual_count > 0` is a failure, not a warning.** The pass is reported failed, the alert in
[`../observability/prometheus/rules/vps.rules.yaml`](../observability/prometheus/rules/vps.rules.yaml)
(`DocAgentBackupExpiryResidual`) fires, and the next pass does not treat the window as clean.

Residual archives are also a **privacy** failure, not merely a cost one: an archive past its
retention is personal data held with no retention basis. Treat it as such.

### What is recorded, and what is not

Recorded: dates, counts, byte totals, durations, run ids, destination prefix. **Never** an object
key, a filename, a tenant name or a subject reference — a listing of expired archive names would
itself be a disclosure.

## 4. Interaction with an erasure request

A subject's erasure cannot edit an archive — archives are immutable ciphertext. The project's
answer is **not** to pretend otherwise:

1. The erasure is applied to every **active** store immediately and verified there
   (`../../packages/db/schema/erasure.md`).
2. The erasure is recorded in `erasure_register`, which outlives the archives.
3. Any archive written **before** the erasure still contains the data. It is never restored
   without the replay ([`restore/erasure-replay.md`](restore/erasure-replay.md)).
4. The archive ages out within **at most 30 days**, after which no copy remains anywhere.

So the honest statement to a subject is: erased from all active systems now, and gone from
backups within 30 days, with no path by which a backup can return the data to service unreplayed.
**Never report "erased" without the proof in step 1 and the replay guarantee in step 3.**

## 5. Alerts

| Condition | Rule | Severity |
| --- | --- | --- |
| No successful archive for a scope in 26 h | `DocAgentBackupMissed` | critical |
| Archive below its size floor (`scope.md` §3) | `DocAgentBackupSizeAnomaly` | warning |
| Archive verification failed | `DocAgentBackupVerifyFailed` | critical |
| Expiry pass left residuals | `DocAgentBackupExpiryResidual` | critical |
| Last successful restore drill older than its interval | `DocAgentRestoreDrillStale` | warning |

Defined in [`../observability/prometheus/rules/vps.rules.yaml`](../observability/prometheus/rules/vps.rules.yaml).
Silence is treated as failure: a scope that reports nothing is alerting, not idle.

## 6. Not verified

- No expiry pass has run. The `residual_count` check has never executed. **[NEEDS-HOST]**
- No archive has aged out of a 30-day window, because no archive is 30 days old.
- Bytes-reclaimed figures and pass duration are unmeasured; §1's horizons are policy, not
  observation.

## 7. Related

- [`scope.md`](scope.md) · [`encryption.md`](encryption.md) · [`keys.md`](keys.md)
- [`restore/erasure-replay.md`](restore/erasure-replay.md) — why the register outlives the window
- [`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) — the authoritative table
- [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md) — per-store verification queries
- [`../../docs/runbooks/10-erasure-job-stuck.md`](../../docs/runbooks/10-erasure-job-stuck.md)

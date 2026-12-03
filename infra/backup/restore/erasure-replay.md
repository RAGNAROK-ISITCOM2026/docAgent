# infra/backup/restore/erasure-replay.md — the mandatory step before a restored store serves traffic

> Status: **specified, never executed.** No replay has run. Required by
> `scripts/backup-run.sh` (`REQUIRED_DOCS`, `:140`) and implemented by
> `infra/backup/restore/erasure-replay.sh` — **which does not exist yet**; `scripts/restore-drill.sh`
> binds three of its sixteen steps to it (`STEP_IMPL`, `:141-143`).
>
> **A restore without a verified replay is a breach, not a recovery.**

## 1. Why this file exists

Backups are immutable ciphertext. They cannot be edited, so an archive written before a
subject's erasure still contains that subject's data — until the archive ages out.

Restoring such an archive **resurrects data a subject asked to have erased.** The platform's
answer is not to hope nobody notices. It is:

- the **erasure register is kept separately from the archives**, so it survives a restore of the
  very data it describes;
- every erasure recorded at or after the archive's timestamp is **replayed** against the restored
  copy;
- the replay is **verified by re-query**, not by exit code;
- and **access stays blocked until the verification returns zero residuals.**

Three of the restore drill's sixteen steps are this file, and all three are `mandatory=yes`:
`erasure-register-fetch` → `erasure-replay` → `erasure-replay-verify`.

## 2. Where the register lives, and why not with the backups

| Property | Requirement |
| --- | --- |
| Location | A store **independent of the archives and of the restored target** — not inside any backup scope |
| Retention | **36 months** (`../../../packages/db/schema/retention.md:52`) — must outlive the 30-day backup window it is replayed against |
| Contents | `tenant_id`, subject/document reference, erasure action, the verification query, counts, `verified_at`. Never an excerpt, never a filename |
| Integrity | Append-only. An erasure record is evidence; deleting one destroys the proof that erasure happened |

If the register lived in the `postgres` backup scope, restoring that scope would roll the register
back to its pre-erasure state and the replay would have nothing to replay. That is the whole
reason for the separation — it is not redundancy, it is a correctness requirement.

## 3. The watermark — what "since the backup" means

`archive-select` records the archive set's timestamp. `../encryption.md` §4 writes
`erasure_register_high_water` into the manifest: the register's latest `verified_at` at the moment
the archive was taken.

`erasure-register-fetch` reads every register entry with `verified_at >= erasure_register_high_water`.

Two rules make this safe:

- **Fetch is inclusive and overlapping, never exclusive.** Re-replaying an erasure that was
  already applied is harmless (§5, idempotence). *Missing* one is a breach. When in doubt, widen
  the window.
- **A gap is a failure.** If the register is unreachable, or its entry count cannot be
  established, the step reports failed — `STEP_VERIFY` requires *"register reachable, entry count
  recorded, no gap"*. An unknown number of outstanding erasures is not zero outstanding erasures.

## 4. Replay targets — every store, or it is not replayed

From `scripts/restore-drill.sh:157-168`. An erasure replayed against one store is not replayed.

| Store | Targets |
| --- | --- |
| PostgreSQL | `documents`, `document_versions`, `document_tags`, `document_acl` |
| PostgreSQL | `document_sensitivity`, `document_ir_refs` |
| PostgreSQL | `findings`, `claims`, `evidence_refs`, `approvals` |
| PostgreSQL | `exports`, `export_links`, `s3_object_pointers` |
| PostgreSQL | `run_events`, `run_checkpoint_refs`, `jobs`, `runs` |
| PostgreSQL | `audit_log` pseudonymized entries for the erased subject |
| Object storage | originals, rendered pages, OCR artifacts, snapshots, export files |
| Qdrant | points by `tenant_id` + `document_id`, payload filters |
| Redis | cache keys carrying `tenant_id` + `user_id` + ACL version + corpus |
| Tinyauth | account and session rows for an erased account |

**Redis is in the list even though it is never backed up.** A restored PostgreSQL plus a warm
cache from before the restore is an inter-tenant leak: the cache would answer with pre-erasure,
pre-incident ACL decisions. The replay flushes the affected key space.

**Qdrant is in the list because vectors are personal data** — same ACL, same retention, same
erasure as their document.

**`audit_log` is the one partial case, and it is deliberate.** Audit entries are retained 12
months under the legal-obligation basis and hold only a pseudonym. The replay does not delete
them; it re-applies the anonymisation of the `users` row that could resolve the pseudonym, which
is what breaks the link. `../../../packages/db/schema/erasure.md` states this limit, and the subject is
told it explicitly.

## 5. Idempotence and suspension

- **Every replay step is idempotent and re-runnable.** Replaying a completed erasure must report
  `done` and change nothing. This is what lets §3 widen the window without risk, and what lets a
  failed drill be retried from the start.
- **A legal obligation to retain suspends an erasure**, with a recorded reason and date. A
  suspended erasure is reported as suspended — never silently skipped, and never counted as done.

## 6. Verification — the part that cannot be an exit code

`erasure-replay-verify` re-queries **every** target in §4 for residual traces. It does not trust
the replay's own report.

- Each query is the one registered in `../../../packages/db/schema/erasure.md` for that store, bound with
  `:tenant_id` plus the subject or document identifier.
- Each returns a **count**. `erasure_register` refuses to store a verification query that does
  not begin with `select count` (`0004_rights`).
- **Expected result: 0, for every target.** `STEP_VERIFY` requires *"zero residual traces across
  every erasure target"*.

Object storage and Qdrant have no SQL: the check is a `HEAD` per known key counting non-404
responses, and a control search per collection expected to return 0 points.

### A store that cannot be checked is a FAILURE

Not "unverified", not "skipped", not "assumed clean". Absence of proof is a failure, exactly as
`scripts/erasure-e2e-test.sh` already implements for the live path. The consequences:

1. The drill is **FAILED**.
2. `access-release` **refuses** — `STEP_VERIFY` is *"release refused while any verification is
   outstanding"*. The restored copy serves no traffic.
3. The subject's rights request stays **open** with access blocked.
4. An alert fires and [`../../../docs/runbooks/10-erasure-job-stuck.md`](../../../docs/runbooks/10-erasure-job-stuck.md) applies.

## 7. What is reported, and what must never be

Reported per store: target name, entries replayed, residual count, duration, outcome.

**Never:** a subject identifier, an email, a filename, an object key, an excerpt, or the bound
parameter values of a verification query. `restore-drill.sh` already states this —
*"Reported by store and target name with counts — never a subject identifier, never a filename,
never an excerpt."* Field names are constrained by
[`../../observability/allowlist.json`](../../observability/allowlist.json).

The paradox is intentional: proving that personal data is gone must not itself log personal data.
Counts are sufficient, because the only acceptable count is zero.

## 8. Implementation contract for `erasure-replay.sh`

Not written. `restore-drill.sh` calls it with three subcommands, under the `full` calling
convention (`--target --archive-dir --archive-set --correlation-id`):

| Subcommand | Must do | Must report |
| --- | --- | --- |
| `fetch` | read register entries with `verified_at >= high_water`; refuse on unreachable register | entry count, watermark, `no gap` assertion |
| `replay` | apply every fetched erasure to every §4 target; idempotent; honour suspensions | per-store `done`/`suspended` counts |
| `verify` | re-query every §4 target per `erasure.md` | per-store residual count; **non-zero ⇒ exit non-zero** |

Hard requirements: never write to a live store; never print a bound parameter value; never read
or print key material; exit non-zero when any target is unverifiable. **[NEEDS-HOST]** to execute.

## 9. Related

- [`runbook.md`](runbook.md) — the ordered restore steps this sits inside
- [`../README.md`](../README.md) §5 — the erasure replay rule · [`../retention.md`](../retention.md) §4
- [`../../../packages/db/schema/erasure.md`](../../../packages/db/schema/erasure.md) — the verification queries
- [`../../../packages/db/schema/retention.md`](../../../packages/db/schema/retention.md) — register retention
- [`../../../docs/runbooks/02-restore-from-backup.md`](../../../docs/runbooks/02-restore-from-backup.md)
- [`../../../docs/runbooks/10-erasure-job-stuck.md`](../../../docs/runbooks/10-erasure-job-stuck.md)

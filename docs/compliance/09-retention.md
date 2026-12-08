# 09 - Retention: per-category durations, no unlimited value

> Deployment unit: all
> Spec sections: 08A-F
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** Durations are
proposals; each is adjustable by the tenant within the platform maximum and **none may be
unlimited**. The tenant validates the document durations as controller; the operator validates the
account, security and operational durations. **[NEEDS-SIGNOFF]**

Art. 5(1)(e) requires personal data to be kept no longer than necessary for the purpose. A duration
with no end is therefore not a retention policy, it is the absence of one.

## 1. The three registers, and which one wins

A duration can be written in three places. They must agree, and today they do not.

| Register | What it is | Granularity | Authority |
|---|---|---|---|
| This document | the tenant-facing and operator-facing policy | data category | the policy the parties agree to |
| `packages/db/schema/retention.md` | the engineering register, per column, citing the migration | column | what the schema must enforce |
| `services/api/app/privacy/retention.py` | the runtime table and its validator | logical store | what the API accepts |

**Rule:** a change to any one of the three is incomplete until the other two match. The acceptance
check is that the duration a tenant can actually store equals the duration this document promises.

**Known disagreement, as audited.** `services/api/app/privacy/retention.py:26` caps the logical
store `postgres.documents` at **30 days**; `packages/db/schema/retention.md:34` records **36 months** for
`documents.original_filename` and related columns. `validate_duration`
(`services/api/app/privacy/retention.py:56`) rejects anything above its maximum, so a tenant policy
matching the engineering register would be **refused by the API**. Nothing reconciles the two:
`scripts/migrate-check.sh` is referenced by no workflow under `.github/`. Resolve this before a
tenant is asked to choose a duration. **[NEEDS-SIGNOFF]** — the correct value is a policy decision,
not a code fix.

**Second disagreement, found and closed 2026-12-03 — exports.** `packages/db/schema/retention.md` recorded
**30 days** for export objects, against **7 days** in `services/api/app/privacy/retention.py:37`
(`objects.exports`), in row 3 of §2 below, in `services/api/app/privacy/README.md`, and in
`scripts/erasure-e2e-test.sh`'s retention rows. Four registers said 7 and one said 30, so unlike
the case above this needed no policy decision — the engineering register was the lone outlier and
has been corrected to 7 days. It is recorded here rather than fixed silently because it is the
same class of defect as the `postgres.documents` disagreement, it survived every previous review
of this document, and §1's rule is that the three registers must agree: a second breach of that
rule is evidence about how well the rule is enforced, not a detail.

That enforcement is now partly mechanical.
`packages/db/tests/test_erasure_register_queries.py::test_the_export_retention_clock_is_seven_days_in_every_register`
reads the duration out of `retention.py`, out of row 3 below, and out of `packages/db/schema/retention.md`,
and fails if they differ. **No equivalent check exists for the other sixteen rows**, so the
`postgres.documents` disagreement above is still discoverable only by reading, and a third
disagreement would be too.

**The export clock, and what populates it.** Row 3's clock is "export creation", which in the code
is `ExportManifest.exported_at`. `ExportManifest.expires_at` is the in-record copy of that
deadline and **nothing populated it** — it was nullable with no writer, which is an object with no
end of life and therefore not a retention policy at all (§1's opening sentence). The decision:
`expires_at = exported_at + 7 days`, written by **the caller of `build_manifest()` in the export
consumer**, reading the duration from `objects.exports` in `retention.py` rather than from a
literal, so this document and the two registers stay the only authorities. A manifest whose
`expires_at` is still null is a retention failure the sink must refuse, not a value to default.
The **15-minute link (row 4) is a separate clock** and never substitutes: an expired link leaves
the object itself wholly present. Full engineering detail, including the manifest sidecar object,
is in `packages/db/schema/retention.md` and `packages/db/schema/erasure.md`.

## 2. Policy table

Durations are maxima unless marked mandatory-tenant-choice. "Clock" is the event the countdown
starts from.

| # | Data category | Proposed duration | Clock | End of life | Store |
|---|---|---|---|---|---|
| 1 | Documents, versions, Document IR, findings | **tenant-defined, mandatory, finite**; contract end + 30 days at the outside | document creation, or version superseded | full deletion | PostgreSQL + object storage |
| 2 | Quarantine and incomplete uploads | 7 days | upload start | deletion | PostgreSQL + object storage |
| 3 | Exports — file | 7 days | export creation | deletion | object storage |
| 4 | Exports — download link | **15 minutes** | link issue | revocation | signed link |
| 5 | Chunks and vectors | same as their document | document clock | point deletion | Qdrant (optional, P2) |
| 6 | LangGraph checkpoints and run state | 7 days | run end | deletion | PostgreSQL / state store |
| 7 | Redis cache | **1 hour maximum, TTL always set** | write | TTL expiry + prefix invalidation on any ACL change | Redis |
| 8 | RabbitMQ queues / DLQ | queue 24 h, DLQ 7 days | enqueue | expiry | RabbitMQ |
| 9 | Worker temporary files | life of the job, 1 hour cap | job start | destroyed at job end | worker tmpfs |
| 10 | Technical logs and traces | 30 days | emission | deletion | logs |
| 11 | Audit and security journal | **12 months** | event | deletion; identity already pseudonymous | PostgreSQL `audit_log` |
| 12 | Accounts | usage period + 30 days | membership revoked / account erased | deletion; identity anonymised, audit pseudonym kept to the audit horizon | PostgreSQL `users` |
| 13 | Rights requests and their proof | 36 months | request closed | deletion, after aggregation into a yearly statistic | PostgreSQL `rights_requests` |
| 14 | Erasure register | 36 months — must outlive the backup rotation it is replayed against | verified | deletion | PostgreSQL `erasure_register` |
| 15 | Retention policies and purge records | while active, then 36 months | superseded / finished | deletion | PostgreSQL |
| 16 | Backups | 30 days rolling | archive creation | expiry, plus erasure replay on restore | backup destination |
| 18 | Assistant conversations (ADR 0023): the user's messages, generated replies, cited block ids | **7 days** | message sent | deletion by the purge job; until it runs, expired rows are excluded from every read but remain on disk — the purge job is **not yet scheduled** (§4) | PostgreSQL `assistant_messages` |
| 17 | Provider-side copies | the provider's stated retention — **not the operator's to set** | submission | the provider's own expiry; a deletion request in mode C where the API allows | external provider |

Rows 13–15 are kept under a legal-obligation rationale: they are the evidence that a request was
answered and that a purge ran. Deleting them on request would delete the proof that the subject's
data was deleted. That limit is explained to the subject rather than hidden —
[`11-subject-rights-runbook.md`](11-subject-rights-runbook.md) §7.

Row 17 is the honest one: in modes B and C the operator cannot shorten a provider's retention. The
tenant must be shown the provider's stated figure before activation
([`07-subprocessors.md`](07-subprocessors.md) §3), and it must appear in the erasure report
([`10-erasure.md`](10-erasure.md) §5).

## 3. Rules

1. **No unlimited duration.** Not "until further notice", not a blank field, not a very large
   number. Implemented: `validate_duration` (`services/api/app/privacy/retention.py:56`) rejects
   `None`, zero and negative values, and anything above the per-store maximum; `duration_days` is
   `NOT NULL` in `retention_policies` (`packages/db/migrations/versions/0005_retention.py:135`), whose
   docstring records that "keep indefinitely" is not representable. Proved by
   `services/api/tests/unit/test_privacy_erasure.py::test_no_retention_duration_is_unlimited` and
   `::test_retention_rejects_a_duration_over_the_policy_maximum`.
2. **A policy needs a basis and a purpose.** `retention_policies.legal_basis` and `.purpose` are
   both `NOT NULL` (`0005_retention.py:133`), so a duration cannot be stored without them.
3. **Every new store or column appears here, in `packages/db/schema/retention.md` and in
   `packages/db/schema/erasure.md` in the same change**, before it may hold real data. An unknown store has
   no rule and therefore may hold nothing: `rule_for` raises rather than defaulting
   (`services/api/app/privacy/retention.py:53`), proved by
   `::test_an_unknown_store_has_no_retention_rule`.
4. **A shortened duration applies to data already held**, not only to new data.
5. **A lengthened duration is not retroactive** for data already deleted, and needs a reason
   recorded against the policy row.
6. **Vectors are personal data.** They inherit their document's duration, ACL and erasure.

## 4. The purge job

Required behaviour: run daily; select rows whose clock plus duration has passed; delete or anonymise
per the end-of-life action; record per-store counts of rows scanned and purged; verify with a count
that returns zero; **alert on failure**; resume from a cursor rather than restarting; bind one
tenant per transaction.

A purge must never log the data it deleted. The proof is a count — `0005_retention.py:24` states
exactly this, and `retention_purge_runs` holds counts and an opaque cursor, never a value copied out
of the column it purged.

**Implementation status: the job exists; no store adapter does.**
`services/api/app/privacy/purge_job.py` implements the behaviour above and writes a
`retention_purge_runs` record for every sweep, which is what was missing: the table existed and
nothing wrote to it. It walks the retention table, computes each store's cutoff from its declared
duration, deletes in bounded batches, verifies with a count that must return zero, resumes from a
cursor, runs one tenant per call, suspends on a legal hold with the reason recorded, and raises a
security-level alert for any store that fails or cannot be verified. Its limits are explicit:
batch 500, 200 batches per store per run, 120 s per store, a 3 600 s run window.

A store with no purger wired is recorded as `skipped` with `reason_code=no_purger_configured` —
never as purged. That is deliberate: an un-enforced duration has to be visible.

**What is still missing, and it is the part that deletes things.** No `StorePurger` adapter exists
for any real store, so running the job today purges nothing and records every store as `skipped`.
Every duration in §2 therefore remains **declarative in a deployed system**, even though the
schedule, the proof and the alerting are now implemented and tested
(`services/api/tests/unit/test_retention_purge_job.py`, 20 tests). The remaining work is one
adapter per store, plus a scheduler to invoke the job daily per tenant.

Consequence, plainly: **the platform still cannot demonstrate art. 5(1)(e) in a deployed system**,
and a retention commitment made to a tenant or a data subject would still be unfounded until the
store adapters and the daily schedule exist. What changed is that the gap is now one of adapters
rather than of design, and a failure is loud rather than silent.

## 5. User activity records

Activity records exist for security, audit and evidence. They are **never** used to evaluate, rank
or score a person, and are not made available for that purpose. Statistics derived from them are
aggregated with a minimum population threshold. Identifiable access is limited to the `auditor` role
and is itself recorded. Horizon: 12 months (row 11). Spec `08A-I`.

## 6. Review triggers

A new store, column, provider, region or sub-processor; a new document type; enabling RAG; a change
of provider mode; a change in a tenant's legal obligation; any accepted ADR that moves data.

## 7. Related

- [`10-erasure.md`](10-erasure.md) — the same stores, from the deletion side.
- [`04-legal-basis-register.md`](04-legal-basis-register.md) — the basis a policy row needs.
- [`07-subprocessors.md`](07-subprocessors.md) — provider-side retention.
- `packages/db/schema/retention.md` — the per-column engineering register.
- [`../runbooks/02-restore-from-backup.md`](../runbooks/02-restore-from-backup.md) — why the erasure
  register must outlive the backups.
- [`../spec-index.md`](../spec-index.md) — `08A-F`.

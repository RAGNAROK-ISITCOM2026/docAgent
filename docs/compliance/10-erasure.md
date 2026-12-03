# 10 - Erasure across every store, with proof

> Deployment unit: all
> Spec sections: 08A-G
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance, and it is not
evidence that any erasure has been performed.** As audited, no erasure has ever been executed and
verified against a live stack. **[NEEDS-HOST]** for the end-to-end proof.

The rule this document exists to enforce: **never report "erased" without proof.** A store whose
verification cannot run is a **failed** erasure, not an unverified one. While any store is unproven,
the request stays open and access stays blocked.

## 1. The procedure

1. **Verify the requester's identity** without collecting more than necessary —
   [`11-subject-rights-runbook.md`](11-subject-rights-runbook.md) §3.
2. **Block access immediately**, at the moment the request is opened, not when deletion starts.
3. **Cancel running jobs** touching the target, so a worker does not re-create what was deleted.
4. **Check for a legal retention obligation.** If one applies, erasure is **suspended**, with the
   reason and the date recorded, and the subject is told. Suspension is not refusal.
5. **Execute the per-store steps** (§3). Each step is idempotent and re-runnable.
6. **Verify each store** with its query, expecting zero.
7. **Report**: per-store status, action, verification timestamp, residual count, and the reason any
   store is open or blocked.
8. **Close only when every store is proven.** Otherwise the request stays open, access stays
   blocked, and an alert is raised.

## 2. What counts as proof

A store is proven only when **all three** hold: state is `done`; a verification timestamp exists;
and the residual match count is **exactly zero**.

`done` alone is not proof. This is implemented: `StoreErasureState.proven`
(`services/api/app/privacy/schemas.py:77`) requires the state, the timestamp and
`proof_count == 0`; `rights.recompute` (`services/api/app/privacy/rights.py:71`) derives the request
state from the per-store proofs and never the other way round; `assert_complete` (`rights.py:113`)
raises `erasure_incomplete` rather than returning a reassuring answer.

Proved by, in `services/api/tests/unit/test_privacy_erasure.py`:
`test_done_without_a_proof_count_is_not_proof`, `test_residual_matches_are_a_failure`,
`test_unverifiable_store_keeps_access_blocked`, `test_failed_store_never_promotes_to_completed`,
`test_one_pending_store_keeps_the_request_open`, `test_all_stores_proven_completes_and_unblocks`,
`test_applying_the_same_result_twice_is_idempotent`,
`test_the_checklist_covers_every_store_in_the_retention_table`,
`test_an_unknown_store_cannot_be_reported`,
`test_assert_complete_raises_without_naming_personal_data`.

A failed store never promotes the request to `failed`, because `failed` invites an operator to treat
the matter as closed. It stays open.

## 3. Per-store erasure table

Seventeen logical stores are on the checklist (`services/api/app/privacy/retention.py:25`), covering
the categories below. The per-column SQL and the exact verification queries live in
`db/schema/erasure.md`; this table is the compliance view.

| # | Store | Erasure action | How it is verified | Expected |
|---|---|---|---|---|
| 1 | PostgreSQL — documents, versions, blocks | row delete, cascading by composite key | count by `tenant_id` + `document_id` | 0 |
| 2 | PostgreSQL — author references | anonymise in place, so foreign keys survive | count of rows still naming the subject | 0 |
| 3 | PostgreSQL — jobs, runs, run events | cascade delete; `idempotency_key` overwritten | count by `tenant_id` + `document_id` | 0 |
| 4 | PostgreSQL — upload sessions, idempotency keys | row delete | count | 0 |
| 5 | PostgreSQL — audit journal | **not erased**: pseudonymous, kept 12 months under legal obligation; the link is broken by anonymising the `users` row | count of resolvable pseudonyms for the subject | 0 |
| 6 | Object storage — documents, quarantine, Document IR | delete **every object version**, quarantine included | HEAD per known key, count responses that are not 404 | 0 |
| 7 | Object storage — exports | delete every export object **and revoke its link** | HEAD per export key | 0 |
| 8 | Qdrant — chunks and vectors (optional, P2) | **real point deletion** filtered by `tenant_id` + `document_id`, never a soft flag | filtered point count, i.e. a control search | 0 |
| 9 | Redis — cache | delete by key prefix; **TTL alone is not erasure** | `SCAN` for the key pattern | 0 keys |
| 10 | RabbitMQ — queues and DLQ | drain or discard referencing messages; references only | queue and DLQ depth for the reference | 0 |
| 11 | LangGraph — checkpoints and run state | delete | count by run reference | 0 |
| 12 | Worker temporary files | destroyed at job end; tmpfs | no residual path for the job | 0 |
| 13 | Logs and traces | **nothing to erase** — content was never there; a hit is an **incident**, not a cleanup task | `scripts/log-leak-test.sh` searches for the canary | 0 matches |
| 14 | Identity component | account and sessions deleted | count of sessions and the account | 0 |
| 15 | Backups | cannot be edited in place → **erasure replay on restore**, driven by register rows flagged for replay | `scripts/restore-drill.sh` replays and re-runs every query above | 0 for every query |
| 16 | External provider | deletion request where the API allows it (mode C); otherwise the provider's stated retention is reported | provider confirmation, or the stated retention | see §5 |
| 17 | Already-exported files — **art. 19** | inform each recipient of the erasure or rectification, so they can act | the notification record | one per recipient |

Rows 5, 13, 15, 16 and 17 are the ones that cannot be answered with "deleted". They are answered
with the truth, which is why each has a distinct verification.

## 4. Art. 19: informing recipients

Art. 19 obliges the controller to communicate a rectification, erasure or restriction to each
recipient to whom the data was disclosed, and to inform the subject of those recipients if asked.

Here the recipients are: anyone who received an export; any activated external provider; any
downstream system a tenant pushed results into.

**Implementation status: not implemented.** There is no export-recipient register and no
notification mechanism. Row 17 is therefore a **manual obligation on the tenant** today, and the
tenant must be told so — this is the kind of gap discovered during a subject complaint rather than
during a release. Tracked in `services/api/app/privacy/README.md` §4.

## 5. The provider-side limit

Mode A: nothing left the VPS, so there is nothing to erase.

Mode C: the operator requests deletion where the provider's API allows it, and records the request
and the response. Where the API does not allow it, the report states the provider's stated retention
and the date the data will expire.

Mode B: the provider is the tenant's own processor. The operator informs the tenant and reports the
provider's stated retention. It does **not** claim deletion it cannot perform.

In every case the report distinguishes **deleted and verified** from **expiry scheduled**.
Conflating the two would be reporting "erased" without proof. Status: mode C deletion requests are
a P1 item, not implemented.

## 6. Backups

A backup cannot be edited, so erasure there is not deletion but **replay**: the erasure register is
kept separately from the archives and replayed against any restored copy **before that copy serves
traffic**. A restore without a verified replay resurrects erased data, which is a breach, not an
operational detail.

This is why the erasure register's retention (36 months) must outlive the backup rotation (30 days)
— [`09-retention.md`](09-retention.md) rows 14 and 16. Procedure:
[`../runbooks/02-restore-from-backup.md`](../runbooks/02-restore-from-backup.md).

## 7. Legal retention obligations suspend erasure

Where a law requires the operator or the tenant to keep data, erasure is suspended for that data
only, with the obligation named, the scope recorded, and an end date. The subject is told which
data, why, and until when. Everything outside the obligation is still erased.

**Implementation status: not implemented.** There is no legal-hold state, column or code path.
`rights_requests` has a `refusal_code`, which is not the same thing — a suspension is not a refusal.

## 8. Implementation status summary

| Requirement | Status |
|---|---|
| Proof rule: no completion without per-store proof | **implemented and tested** (§2) |
| Idempotent, re-runnable step reporting | **implemented and tested** |
| Checklist covers every store in the retention table | **implemented and tested** |
| Access blocked from the moment the request opens | **computed**, but nothing consumes it — see below |
| Per-store execution (actually deleting anything) | **not implemented** — no `erasure/` step modules exist |
| Running-job cancellation | not implemented |
| Alert on a failed store | not implemented; only an informational log line |
| Legal hold | not implemented (§7) |
| Art. 19 recipient notification | not implemented (§4) |
| Provider-side deletion (mode C) | not implemented (P1) |
| Vector control search after point deletion | not implemented (P2) |
| End-to-end erasure test in CI | `scripts/erasure-e2e-test.sh` exists, is in **no** workflow, and has never run **[NEEDS-HOST]** |
| Persistence of requests, steps and the register | **not implemented** — the tables exist, no repository writes them |

On "access blocked": the ACL predicate does refuse a blocked record
(`services/api/app/policy/acl.py:79`, proved by
`services/api/tests/unit/test_acl_predicate.py::test_blocked_access_outranks_the_acl`), and a frozen
record refuses export (`acl.py:82`). But nothing sets those flags from an open request —
`rights.access_blocked_for` (`services/api/app/privacy/rights.py:127`) has no caller. The two halves
exist and are not joined, so **an open erasure or restriction request does not currently block
anything**.

## 9. Related

- [`09-retention.md`](09-retention.md) — the same stores, from the duration side.
- [`11-subject-rights-runbook.md`](11-subject-rights-runbook.md) — the request workflow and
  deadlines.
- `db/schema/erasure.md` — per-column actions and the exact verification queries.
- [`../runbooks/10-erasure-job-stuck.md`](../runbooks/10-erasure-job-stuck.md) — what to do when a
  step fails.
- [`../runbooks/02-restore-from-backup.md`](../runbooks/02-restore-from-backup.md) — erasure replay.
- [`../spec-index.md`](../spec-index.md) — `08A-G`.

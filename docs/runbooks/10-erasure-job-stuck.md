# 10 - Erasure job stuck or failed on a store
Status: untested
Severity: SEV2

> Deployment unit: api (Privacy Service), worker-agent, data services
> Spec sections: 08A-F, 08A-G
> Phase: P0

**State: written, never executed.** `scripts/erasure-e2e-test.sh` has never been run against a
live stack. The register it enumerates is filled for revisions `0001_tenancy` … `0006_audit_log`,
but no erasure has ever been proven.

The rule this runbook exists to enforce: **never report "erased" without proof.** A store whose
verification query is missing or cannot run is a **failed** erasure, not an unverified one. So the
default state while you work is: **the request stays open, and access stays blocked.** Fail closed
is the easy part; the hard part is resisting the pressure to close the request because "it's
probably fine".

Severity rises to **SEV1** if the one-month deadline is at risk, or if the failure means erased
data is still readable.

## Symptoms

- Alert: erasure job stuck or failed; retention purge failed.
- `rights_request_steps` has a step that is not `done`, or is `done` but not `verified`, or is
  verified with `verification_result_count` non-zero.
- `docagent.privacy` or `docagent.privacy.dlq` backing up
  ([`05-rabbitmq-dlq-triage.md`](05-rabbitmq-dlq-triage.md)).
- `scripts/erasure-e2e-test.sh` red in CI.
- A subject or a `tenant_admin` asks for confirmation and there is none to give.

## Impact

| Consequence | Detail |
| --- | --- |
| Legal | The one-month deadline keeps running. A justified extension to two months must be **announced** to the subject, not assumed. |
| Access | Blocked for the affected data until every step is proven. That is correct behaviour, not an outage to be fixed. |
| Reporting | Nothing may be reported as erased. A partial erasure reported as complete is a breach ([`11-data-breach-response.md`](11-data-breach-response.md)). |

The fifteen stores, each with its own action and its own proof — erasing the source of truth is
**not** erasure:

`postgres` · `postgres-audit` · `objects-documents` · `objects-quarantine` · `objects-exports` ·
`qdrant` · `redis` · `rabbitmq` · `checkpoints` · `worker-temp` · `logs-traces` · `identity` ·
`backups` · `provider` · `exported-copies`

Three have non-obvious semantics and are the usual stuck points:

- **`postgres-audit`** — `audit_log` is **not erased on request**. It is retained 12 months under
  the legal-obligation basis as a pseudonym; erasure breaks the link by anonymising the `users`
  row that could resolve the hash. **The subject is told this limit explicitly.** A "stuck" audit
  step is often this rule being misread as a failure.
- **`backups`** — archives cannot be edited in place. The obligation is recorded
  (`backup_replay_required`) and discharged by **erasure replay on restore**, not by editing an
  archive. A pending replay obligation is not a failed step.
- **`logs-traces`** — there is nothing to erase, because telemetry must never have contained
  content. A hit here is an **incident**: [`09-log-leak-incident.md`](09-log-leak-incident.md).

## Checks

Read-only and ordered. Every query returns a **count**, never content — a proof that quoted the
data it checked would itself be a leak.

1. **Enumerate what must be proven.** Read-only; asserts nothing.
   ```
   scripts/erasure-e2e-test.sh --list-stores
   scripts/erasure-e2e-test.sh --list-retention
   scripts/erasure-e2e-test.sh --list-procedure
   scripts/erasure-e2e-test.sh --help
   ```
2. **Find the unproven step — this is the single authoritative query.** It is what makes the whole
   erasure reportable:
   ```
   select count(*) from rights_request_steps
   where tenant_id = :tenant_id and request_id = :request_id
     and not (state = 'done' and verified and verification_result_count = 0);
   ```
   Expected when complete: **0**. Anything else names the work left.
3. **Identify which store and why.** Per-store, read `state`, the error code and the
   `correlation_id` from the step row. Diagnose on identifiers: `tenant_id`, `document_id`,
   `request_id`, `job_id`, `run_id`, `correlation_id`.
4. **Run the store's own verification query** from
   [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md). Every query there is bound with
   `:tenant_id` plus the subject or document identifier and begins with `select count` — the
   `erasure_register` table refuses to store one that does not. Expected result per row: **0**.
5. **For object storage**, the check is a HEAD per known key, counting responses that are **not**
   404 — covering `documents.storage_key`, every `ir_storage_key`, **every object version**,
   quarantine included, and the export objects with their links revoked.
6. **For Redis**, confirm deletion by key prefix. **TTL alone is not erasure.**
   ```
   docker compose -p docagent exec redis redis-cli --scan \
     --pattern 'docagent:<tenant_id>:*:<document_id>:*' | wc -l
   ```
   Expected: 0 keys.
7. **For RabbitMQ**, confirm no message still references the job — main queue and DLQ depth for
   that reference must be 0. Messages are references only.
8. **For Qdrant** (if enabled), confirm **real point deletion** filtered by `tenant_id` +
   `document_id` — never a soft flag. Expected: filtered point count 0. Qdrant is not the source of
   truth, but vectors are personal data with the same ACL, retention and erasure as their document.
9. **For `logs-traces`**, the proof is the leak gate, not a delete:
   ```
   scripts/log-leak-test.sh --target <staging> --yes --json
   ```
10. **For `provider` and `exported-copies`**, confirm the provider-side deletion or retention path
    for the tenant's mode, and that art.19 recipients of already-delivered exports have been
    informed. These two are the most often forgotten and the least automatable.
11. **Check for a legal retention obligation** that legitimately **suspends** an individual
    erasure. If one applies, the suspension is recorded with its reason and date — that is a
    recorded exception with the subject informed, not a silent skip and not a failure.

## Actions

Smallest reversible step first.

1. **Confirm access is blocked for the affected data, and leave it blocked.** Expected
   observation: read / retrieval / export / approval refuse for that subject's data.
2. **Confirm the request is still open.** If anything marked it complete, that is the incident:
   go to [`11-data-breach-response.md`](11-data-breach-response.md) and tell the DPO.
3. **Re-run the failed step. Erasure steps are idempotent and re-runnable** — that is a design
   property you should use before escalating. Expected observation: the step reaches
   `state = 'done'`, `verified`, `verification_result_count = 0`.
4. **If the step fails because its store is unreachable, fix the store first.** A down Qdrant, a
   full disk or a dead `worker-agent` is a capacity incident wearing a privacy mask
   ([`04-api-memory-pressure.md`](04-api-memory-pressure.md),
   [`03-ocr-queue-saturation.md`](03-ocr-queue-saturation.md)).
5. **If the step is dead-lettered, triage but do not discard.** Replay through the API after the
   cause is fixed ([`05-rabbitmq-dlq-triage.md`](05-rabbitmq-dlq-triage.md)). Discarding a privacy
   message hides an unproven erasure.
6. **If a verification query is missing or cannot run, that is a P0 defect, not an operational
   problem.** `erasure-e2e-test.sh` enumerates `packages/db/schema/erasure.md` so an omission fails loudly;
   `scripts/migrate-check.sh` requires the revision id in **both** `retention.md` and
   `erasure.md`. Fix the register in a tracked change and re-run:
   ```
   scripts/migrate-check.sh --json
   scripts/erasure-e2e-test.sh --target <staging> --yes --json
   ```
7. **Record the `backups` obligation rather than trying to satisfy it now.** Set/confirm
   `backup_replay_required`; it is discharged at restore time by
   [`02-restore-from-backup.md`](02-restore-from-backup.md). Do not attempt to edit an archive.
8. **Tell the subject the truth about `postgres-audit`.** The audit retention limit is explained
   explicitly; it is not presented as a full erasure.
9. **Only when the step 2 query returns 0 for every store**, close the request and issue the
   erasure report. Then prove the whole path end to end on a non-production target:
   ```
   scripts/erasure-e2e-test.sh --target <staging> --yes --json
   ```
   Without `--yes` the script runs the read-only plan and exits 2; against a production-looking
   target it also requires `--i-understand-production`, and it **creates and erases a synthetic
   test document** — never use a real subject's request as the test.
10. **Never close a request to meet the deadline.** If the deadline will be missed, the honest
    action is the announced, justified extension to two months — not a false report.

## Rollback

| Action | How to undo |
| --- | --- |
| 1 — access blocked | Release only after every verification returns 0 |
| 3 — step re-run | Nothing to undo; idempotent by design |
| 5 — DLQ replay | Cancel the created job; the reference remains in PostgreSQL |
| 6 — register fix | Revert the change; the gate fails again, correctly |
| 7 — replay obligation recorded | Clear it only when a restore has discharged it with proof |

**Point of no return: marking the request complete, or releasing access, before every verification
query returns 0.** Both are one-way: the subject has been told their data is gone, the report has
been issued, and the claim is on the record. If it was false, it is a breach
([`11-data-breach-response.md`](11-data-breach-response.md)), and no later erasure retracts the
false report.

Also irreversible, in the other direction: **the erasure itself**. Once a store's rows and objects
are deleted there is no undo, which is why the order is verify-then-report and never
report-then-verify.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| Any step unproven after a re-run | DPO + operator on call, SEV2 | `request_id`, store name, verification counts, `correlation_id` |
| One-month deadline at risk | DPO, **SEV1** | days remaining; the extension must be justified **and announced** |
| A request was marked complete while a step was unproven | DPO, **SEV1** | [`11-data-breach-response.md`](11-data-breach-response.md) |
| Erased data still readable | security + DPO, **SEV1** | [`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md) if another tenant could read it |
| A canary or content found in `logs-traces` | security + DPO, SEV1 | [`09-log-leak-incident.md`](09-log-leak-incident.md) — a hit is an incident, not a cleanup task |
| A verification query missing from the register | platform owner + DPO | P0 defect; no real document should be accepted while it is open |
| Provider-side deletion cannot be proven | DPO | the provider is a store; an unprovable provider makes every erasure unprovable ([`12-provider-activation.md`](12-provider-activation.md)) |
| A rights request arrived at the operator directly | forward to the owning `tenant_admin` the same day | forwarding does not reset the deadline |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- `request_id`, `tenant_id`, subject identifier **as stored** (`subject_user_id` or
  `subject_contact_hmac` — never a plaintext contact), and the dates: received, deadline, each
  step's attempts, closure.
- Per store: the verification query **result count** at each attempt, and the final 0.
- The `rights_request_steps` state transitions with `correlation_id`.
- Any legal-retention suspension: reason, date, authorising role, and what the subject was told.
- The `backup_replay_required` flag and, later, the restore that discharged it.
- The explicit explanation given to the subject about the `audit_log` retention limit.
- `scripts/erasure-e2e-test.sh --json` and `scripts/migrate-check.sh --json` output.
- The erasure report issued, and by whom.

Retention: `erasure_register` evidence is deleted 36 months after `verified_at`; the
`rights_requests` row is retained as proof that the request was answered, then deleted on
schedule. **Counts and identifiers only** — never the data that was erased, never a filename,
never an email in plaintext. Proof of erasure that quotes the erased data defeats its own purpose.

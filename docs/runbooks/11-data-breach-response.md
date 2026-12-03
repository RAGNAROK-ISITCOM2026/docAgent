# 11 - Data breach response
Status: untested
Severity: SEV1

> Deployment unit: all
> Spec sections: 08A-J, 09, 10
> Phase: P0

**State: written, never executed, and never rehearsed.** `docs/compliance/14-breach-register.md`
does not exist yet, so there is currently **no register to write into** — that is a P0 gap this
runbook depends on and cannot substitute for. The annual breach-procedure test has not been run.
Treat every deadline below as real anyway: a missing register does not pause a legal clock.

**Order: preserve, scope, contain, notify, remediate, record.** Containment that destroys evidence
makes the notification *larger*, because an unknowable scope must be reported as the worst
plausible scope.

**The 72-hour clock starts at awareness, not at confirmation, not at escalation, not when the
investigation finishes.** Awareness means a responsible person knew there was a reasonable
likelihood of a breach. Write that timestamp down in the first five minutes, before anything else,
because you will not reconstruct it later.

## Symptoms

Any of these is a candidate breach — a confidentiality, integrity **or** availability breach:

- A confirmed cross-tenant read ([`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md)).
- Personal data found in logs, traces or metric labels, especially if it shipped off-VPS
  ([`09-log-leak-incident.md`](09-log-leak-incident.md)).
- Data sent to a provider the tenant never activated, or a fallback that happened silently
  ([`07-llm-provider-outage.md`](07-llm-provider-outage.md)).
- A restore that resurrected erased data, or an `erasure-replay-verify` returning non-zero
  ([`02-restore-from-backup.md`](02-restore-from-backup.md)).
- Credential compromise: a forged-identity-header acceptance, a secret in a log, a fork pull
  request that executed on the self-hosted runner.
- Loss of the single VersityGW volume, or an unrecoverable backup — **availability** is a breach
  category too.
- An erasure reported complete that was not ([`10-erasure-job-stuck.md`](10-erasure-job-stuck.md)).

## Impact

Who notifies whom is decided by the role matrix, and getting it wrong wastes the 72 hours:

| Data | Controller | Processor | Who notifies the authority |
| --- | --- | --- | --- |
| Tenant documents and their content | the **tenant** | the operator | the **tenant**; the operator notifies the tenant **without undue delay** so they can |
| Accounts, security, service operation | the **operator** | — | the operator |
| Self-hosted client deployment | the client (both roles) | — | the client |

So the operator's primary legal duty for tenant content is **speed towards the `tenant_admin`**,
with everything the controller needs to make their own assessment. The operator does not decide on
the tenant's behalf, and does not delay telling them while investigating.

Sub-processors in scope: the host, the backup destination, an external observability stack, and
any activated LLM/embedding provider. If a breach touches one, its DPA notification terms apply
too.

## Checks

Read-only and ordered. **Do not restart, redeploy, flush or purge anything until step 6.**

1. **Record the awareness timestamp (UTC), who became aware, and how.** First action, always.
2. **Classify the breach.** Confidentiality (disclosure), integrity (alteration), availability
   (loss or destruction) — it can be more than one.
3. **Preserve evidence, in this order**, into storage that survives a container restart:
   - `audit_log` rows for the window, **as stored** (pseudonymised; resolving a pseudonym needs the
     `auditor` role and is itself logged);
   - container logs for every implicated unit, captured **before** any restart — they rotate, and
     Alloy ships continuously;
   - request metadata: routes, status codes, `correlation_id`, header **names**;
   - the deployed digest set and the merged compose configuration;
   - for a telemetry leak: match **counts** per sink before any purge
     ([`09`](09-log-leak-incident.md) step 1);
   - for a restore: the archive set id, the replay result, the verification counts.
4. **Scope it in counts and identifiers.** Which `tenant_id`s, how many `document_id`s, how many
   `user_id`s/subjects, which data categories (Standard / Personal / **Sensitive** — and an unknown
   classification is treated as Sensitive), what window, and whether the data left the VPS. The
   scope report is counts and identifiers. **It never contains content, an excerpt, a filename or
   an email.**
5. **Determine every store in scope.** Enumerate rather than guess; all fifteen are listed in
   [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md):
   ```
   scripts/erasure-e2e-test.sh --list-stores
   ```
   `postgres`, `postgres-audit`, `objects-documents`, `objects-quarantine`, `objects-exports`,
   `qdrant`, `redis`, `rabbitmq`, `checkpoints`, `worker-temp`, `logs-traces`, `identity`,
   `backups`, `provider`, `exported-copies`. Two are the ones people forget: **`backups`** (a
   breach of an archive is a breach of everything in it, and the archive is encrypted with a key
   **distinct from production** — say which key, by NAME) and **`exported-copies`** (copies already
   delivered; art.19 means recipients are informed).
6. **Confirm the platform's current integrity before you trust any check.**
   ```
   scripts/smoke-test.sh --json
   scripts/vps-capacity-probe.sh --json
   ```

## Actions

1. **Contain with the least destructive control available.** Block access for the affected scope,
   revoke export links, revoke sessions, close the egress destination. Fail closed. Expected
   observation: the exposure path refuses, and the refusals are in the audit log. Containment
   **after** step 3 of *Checks*, never before.
2. **Notify the affected `tenant_admin` without undue delay** — in parallel with the investigation,
   not after it. Give them: nature of the breach, categories and approximate **number** of subjects
   and records, likely consequences, measures taken and proposed, and the operator contact. That is
   what they need to meet their own 72-hour obligation. Say plainly what is not yet known.
3. **Notify the DPO immediately and decide on the authority notice.** For data where the operator
   is controller, the supervisory authority is notified **within 72 hours of awareness** unless the
   breach is unlikely to result in a risk to rights and freedoms — and that assessment is recorded
   with its reasoning either way. If the full picture is not available at 72 hours, notify with
   what you have and supplement; **a late notification needs a justification for the delay, which
   is worse than an incomplete one.** Also check the operator's national law
   (`docs/compliance/15-national-law.md`) for additional or shorter obligations.
4. **Decide on subject communication.** Where the risk to rights and freedoms is high, affected
   subjects are informed without undue delay, in clear language. For people **named inside**
   documents the tenant is the one who can reach them (the art.14 path) — the operator supports,
   the tenant communicates.
5. **Enter it in the breach register** — every breach, including those not notified, with the
   reasoning for not notifying. The register is the thing an authority asks for first.
6. **Remediate and prove it.** Fix the defect in a tracked change with a regression test, then run
   the gates and keep the output:
   ```
   scripts/tenant-leak-test.sh --target <staging> --yes --json
   scripts/log-leak-test.sh --target <staging> --yes --json
   scripts/erasure-e2e-test.sh --target <staging> --yes --json
   scripts/smoke-test.sh --json
   ```
7. **Handle the backup consequence explicitly.** If erased or breached data exists in archives, the
   **erasure register is replayed against any restored copy before it returns to service** — that
   is not optional and not deferrable ([`02-restore-from-backup.md`](02-restore-from-backup.md)).
   A breach does not authorise skipping the replay to recover faster.
8. **Rotate what was exposed.** Any key, token or session in scope:
   [`13-key-rotation.md`](13-key-rotation.md). Refer to keys by **NAME**.
9. **Never remediate by weakening a control, and never close a breach by deleting the records that
   evidence it.** Audit entries are retained 12 months under the legal-obligation basis; deleting
   them is a second, worse incident.

## Rollback

| Action | How to undo |
| --- | --- |
| 1 — containment | Release only after step 6's gates pass, and with the DPO's agreement |
| 2 — tenant notified | Nothing to undo. Send a **correction** if the scope changes; never a retraction |
| 3 — authority notified | Cannot be withdrawn. Supplement it with new findings |
| 6 — code fix | Roll back the digest set; containment goes back on if you do |
| 8 — key rotated | Keys are not un-rotated; see the backup-key trap in [`13`](13-key-rotation.md) |

**Point of no return: the notification itself.** Once the authority and the subjects are informed,
the statements are on the record and can only be supplemented, never retracted. That is the reason
for scoping in counts first — not a reason to delay past 72 hours.

**The earlier, more dangerous point of no return: containment before preservation.** A restart, a
redeploy, a `FLUSHDB`, a log purge or a queue purge destroys the record of what was accessed. After
that the scope is unknowable, and an unknowable scope must be notified as the worst plausible one.

A third: **the 72-hour mark passing without a decision.** There is no action after it that makes
the delay disappear; only a documented justification.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| Any candidate breach | DPO + security, **immediately, SEV1** | awareness timestamp, classification, scope-so-far in counts |
| Tenant content involved | `tenant_admin` of each tenant, via the DPO, without undue delay | nature, categories, approximate numbers, measures, contact |
| Sensitive data, or an unknown classification | DPO, SEV1 | unknown is treated as Sensitive; expect subject communication |
| A sub-processor is implicated (host, backup, external observability, provider) | DPO + platform owner | its DPA notification terms; region; deletion proof |
| Credential or runner compromise | security, SEV1 | assume the VPS is compromised; [`13-key-rotation.md`](13-key-rotation.md) and `15-ci-cd-and-self-hosted-runner.md` |
| Data loss / unrecoverable archive | platform owner + DPO, SEV1 | availability breach: [`02-restore-from-backup.md`](02-restore-from-backup.md) |
| Pseudonym resolution needed for the assessment | `auditor` | the access is logged; record why it was necessary |
| Someone proposes notifying "once we know everything" | DPO | notify at 72 hours with what is known, then supplement |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- **The awareness timestamp**, and the timeline in UTC: awareness, containment, tenant notice,
  DPO decision, authority notice, subject communication, closure.
- Classification (confidentiality / integrity / availability) and the data categories involved.
- Scope as **counts**: tenants, documents, subjects, records, duration; and which of the fifteen
  stores were in scope.
- Preserved artefacts from *Checks* step 3, with their capture times, held in restricted storage.
- The notification decision **and its reasoning** — including a decision *not* to notify.
- Exactly what was sent to the tenant, the authority and the subjects, and when.
- Gate output after remediation: tenant-leak, log-leak, erasure-e2e, smoke — all JSON.
- The defect, the fix commit, the digest sets before and after, the regression test added.
- Keys rotated, by **NAME**, and the rotation completion proof.
- The breach register entry id.

Retention: breach register entries are kept long-term in [`../compliance/`](../compliance/) —
align with the `erasure_register` evidence horizon (36 months after verification) as a floor, and
with the operator's national law where it requires longer. The audit log is 12 months.

**Evidence carries identifiers, categories and counts only.** Never the breached content, never an
excerpt, never a filename, never an email, never a screenshot of a document, never a key value. A
breach file that quotes the data it is about is a second breach — with a longer retention and a
wider audience than the first. If the assessment genuinely cannot be made without content, that
determination is itself the escalation: hand it to the DPO and stop.

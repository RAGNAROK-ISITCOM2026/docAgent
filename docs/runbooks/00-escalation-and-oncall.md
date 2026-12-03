# 00 - Escalation and on-call
Status: untested
Severity: SEV3

> Deployment unit: n-a
> Spec sections: 08A, 10, 11
> Phase: P0

**State: written, never exercised.** No on-call rotation has been staffed and no escalation has
been rehearsed. This file defines the order and the authority; it does not prove anyone is
reachable. Run a call-out drill before trusting it, then set `Status:`.

This runbook is the entry point for every other file here. It names **roles, never individuals** —
a rotation that names people goes stale and then nobody is called.

## Symptoms

Use this when: an alert fires and you do not know who owns it; an incident outgrows the operator
on call; a request arrives that you are not authorised to satisfy (tenant content access, a rights
request, a provider activation).

## Impact

Getting escalation wrong has two failure modes, and the second is worse:

- **Too slow** — a SEV1 sits with one operator who lacks the authority to act. The 72-hour
  authority-notice clock in [`11-data-breach-response.md`](11-data-breach-response.md) runs from
  awareness, not from escalation.
- **Too wide** — the incident is broadcast with document content, a filename or an excerpt pasted
  into a chat. That turns one incident into two, and the chat usually has a longer retention than
  the log you were investigating.

## Checks

Read-only, before you escalate. You are deciding severity, not fixing anything.

1. **Is the platform up at all?**
   ```
   scripts/smoke-test.sh --json
   docker compose -p docagent ps
   ```
2. **Is the host inside its contract?** The floor is **>= 1 GB free system RAM** on an 8 GB /
   4 vCPU / 0 GPU host committing 6592m at steady state.
   ```
   scripts/vps-capacity-probe.sh --json
   ```
3. **Is this a privacy event or a capacity event?** Privacy events escalate differently and
   preserve evidence first. If any of the following is true, it is a privacy event:
   - a reader saw a `document_id` belonging to another `tenant_id`;
   - a log line, span or metric label held content, a filename or an email;
   - an erasure request cannot be proven complete.
4. **Fix the severity before you call.** Guessing low to avoid waking someone is the mistake this
   table exists to prevent.

| Severity | Definition | Response |
| --- | --- | --- |
| **SEV1** | Confirmed or suspected personal-data exposure, cross-tenant read, authentication bypass, or total outage | Call immediately, any hour. Preserve evidence **before** remediating. |
| **SEV2** | Degraded service inside the capacity contract: queue saturation, memory pressure, provider outage, stuck erasure | Call within the hour, in working hours or on call. |
| **SEV3** | Planned or recoverable: a deploy, a provider activation, a key rotation, a move off-VPS | Normal working hours. No call-out. |

## Actions

Escalate in this order. Each step hands over the same artefact: **identifiers**.

1. **Operator on call** — owns every runbook here, may restart units, roll back a digest set, apply
   back-pressure, block access. May **not** read tenant content, widen an ACL, or disable a gate.
2. **Platform owner / `platform_admin`** — owns the host, the digest pins, the stack env files, and
   the keys by NAME. `platform_admin` has **no tenant content access by default**; content access
   requires a tenant authorisation that is time-boxed and logged, and it is recorded in the audit
   log with the authorisation that permitted it.
3. **Security** — owns SEV1. Called directly, without passing through step 2, for a cross-tenant
   read, a forged-identity-header acceptance, a fork pull request that ran on the self-hosted
   runner, or a secret in a log.
4. **DPO / privacy owner** — owns the breach register, the 72-hour decision, the tenant notice and
   the rights-request deadlines. Called for every privacy event, in parallel with security, never
   after it.
5. **`tenant_admin` of the affected tenant** — the controller for their documents. They decide
   provider activation, legal basis, and they are the one who notifies the supervisory authority
   for their own corpus. The operator informs them **without undue delay**; the operator does not
   decide for them.
6. **`auditor`** — the only role with nominative audit-log access, and that access is itself
   logged. Called when an investigation needs to resolve a pseudonym, never for routine triage.

### What a handover contains

```
severity, correlation_id, run_id, job_id, tenant_id, document_id, version_id
time window (UTC), affected unit, the alert name, what you already ran and its exit code
```

### What a handover never contains

Document content or an excerpt, a filename, an email, a prompt, an LLM response, a user question,
a cookie, a token, a key value, or a screenshot of any of these. Refer to a secret by its variable
**NAME**. If you believe the escalation cannot be understood without content, that itself is the
escalation: say so and stop.

## Rollback

Escalating is not a change, so there is nothing to undo — except two things:

| Action taken while escalating | How to undo |
| --- | --- |
| Access blocked for a tenant (fail closed) | Release only after the owning runbook's verification passes, not because the tenant asked |
| A time-boxed `platform_admin` content exception | Let it expire; confirm in the audit log that it did, and that no second one was opened |

**Point of no return: remediating before the evidence is captured.** A restart, a redeploy, a
`FLUSHDB` or a log purge destroys the only record of scope. For SEV1 the order is fixed — preserve,
then scope, then remediate. See [`08`](08-suspected-cross-tenant-leak.md), [`09`](09-log-leak-incident.md)
and [`11`](11-data-breach-response.md).

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| Cross-tenant read, confirmed or suspected | security + DPO, SEV1 | [`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md) |
| Content, filename or email in a log, span or metric label | security + DPO, SEV1 | [`09-log-leak-incident.md`](09-log-leak-incident.md) |
| Any event that may require an authority notice | DPO, SEV1, immediately | [`11-data-breach-response.md`](11-data-breach-response.md) |
| Free RAM below the 1 GB floor | operator on call, SEV2 | [`04-api-memory-pressure.md`](04-api-memory-pressure.md) |
| Queue depth above `QUEUE_BACKPRESSURE_THRESHOLD` (200) | operator on call, SEV2 | [`03-ocr-queue-saturation.md`](03-ocr-queue-saturation.md) |
| Erasure step unverified | DPO + operator, SEV2 | [`10-erasure-job-stuck.md`](10-erasure-job-stuck.md) |
| Deploy failed or must be rolled back | operator on call, SEV2 | [`01-deploy-and-rollback.md`](01-deploy-and-rollback.md) |
| Data loss, corruption, or an applied incompatible migration | platform owner, SEV1 | [`02-restore-from-backup.md`](02-restore-from-backup.md) |
| A rights request reaches the operator directly | forward to the owning `tenant_admin` **the same day** | the one-month deadline keeps running from the tenant's receipt; forwarding does not reset it |

**No escalation path authorises weakening a control.** Not an ACL, not authentication, not the
logging prohibition, not a gate in CI. If the only way to restore service is to weaken one,
escalate and accept the outage.

## Evidence to keep

- The alert name, the severity assigned, and who assigned it.
- The escalation timeline in UTC: detection, first call, each role engaged, resolution.
- `scripts/smoke-test.sh --json` and `scripts/vps-capacity-probe.sh --json` as taken at detection.
- Correlation and run identifiers for everything touched.
- For any `platform_admin` content exception: the tenant authorisation, its time box, and the audit
  entries it produced.

Retention: 12 months with the incident record; privacy events follow the breach register retention
in [`../compliance/`](../compliance/). **Identifiers only** — no content, no filename, no email, no
secret value.

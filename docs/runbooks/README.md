# docs/runbooks — Operator procedures: one file per incident or task, with rollback and evidence

> Deployment unit: n-a
> Spec sections: 08A, 09, 10, 11, 14
> Phase: P0-P3 (deploy, restore, breach and erasure runbooks are P0)

## 1. Responsibility

A runbook is written for the person on call at 03:00 who did not design the system. It states the
symptoms, the impact, the checks to run in order, the actions allowed, how to roll back, when to
escalate, and what evidence to keep. It names concrete commands, dashboards, queue names and
environment variable NAMES — never values, never secrets.

Every runbook is tested at least once before it is trusted, and the test date is in the file.

**Owns**
- One file per incident or operational task, following the standard skeleton below.
- The escalation matrix by role (operator on call, platform_admin, tenant_admin, auditor).
- The evidence-retention rule for each procedure.

**Does not own**
- Compose files, resource limits, alert rules — `../../infra/`.
- Legal obligations and deadlines — `../compliance/` (runbooks execute them).
- Architecture rationale — `../architecture/`.

## 2. Planned structure

```
docs/runbooks/
  README.md                          # this file, plus the standard skeleton
  00-escalation-and-oncall.md        # who is called, in what order, with what authority
  01-deploy-and-rollback.md          # deploy a unit, verify health, roll back   [written, untested]
  02-restore-from-backup.md          # restore PostgreSQL, VersityGW volume, Tinyauth SQLite; verify
  03-ocr-queue-saturation.md         # queue depth above threshold: back-pressure, drain, re-prioritise
  04-api-memory-pressure.md          # API RSS growth, <1 GB system RAM free: shed load, restart safely
  05-rabbitmq-dlq-triage.md          # inspect DLQ by reference, replay or discard, never read content
  06-redis-eviction.md               # eviction or cache miss storm: confirm cache-only, fix TTL/keys
  07-llm-provider-outage.md          # provider down or quota exhausted: no silent fallback, inform tenant
  08-suspected-cross-tenant-leak.md  # freeze, preserve evidence, scope, notify, remediate
  09-log-leak-incident.md            # personal data found in logs or traces: purge, fix, re-test
  10-erasure-job-stuck.md            # erasure failed on a store: keep request open, access blocked
  11-data-breach-response.md         # containment, register, tenant notice, 72-hour authority notice
  12-provider-activation.md          # activate/deactivate an LLM or embedding provider for a tenant
  13-key-rotation.md                 # rotate provider keys, disk-encryption and backup keys
  14-move-qdrant-or-observability.md # move Qdrant or Grafana/Loki off the VPS, with the pre-checks
  15-ci-cd-and-self-hosted-runner.md # zero-to-deployed: pins, env, runner, gates  [written, untested]
  16-local-dev-stack.md             # workstation stack + browser testing          [verified 2026-12-03]
```

### Standard runbook skeleton

```
# NN - <task or incident>
Status: tested YYYY-MM-DD | untested      # untested runbooks are flagged, not trusted
Severity: SEV1..SEV3                      # expected default severity
## Symptoms          # what the operator sees: alert name, dashboard panel, user report
## Impact            # who is affected, which tenants, what is degraded vs lost
## Checks            # ordered, read-only, each with the exact command or dashboard panel
## Actions           # ordered, smallest reversible step first, with the expected observation
## Rollback          # how to undo each action, and the point of no return
## Escalation        # trigger, role to call, what to hand over
## Evidence to keep  # logs, metrics windows, job IDs, decisions; retention period and where stored
```

## 3. Interfaces & contracts

**Inbound**
- Alerts from Prometheus/Grafana: queue depth, API P95, RSS, disk, OCR pages/min, provider errors.
- Rights requests and erasure jobs from the Privacy Service.
- Deploy pipeline results.

**Outbound**
- Evidence packages for the breach register and the erasure reports in `../compliance/`.
- Post-incident ADRs when an incident changes an architectural decision.
- Capacity measurements fed back to `../architecture/09-capacity-model.md`.

**Events**
- Runbooks consume alerts and job status events; they produce audit entries in PostgreSQL. No
  runbook reads document content to diagnose a problem.

## 4. Implementation plan

### P0
- [ ] `00-escalation-and-oncall.md`, `01-deploy-and-rollback.md`, `02-restore-from-backup.md` —
      restore tested at least once in P0, with the restore duration recorded.
- [ ] `03-ocr-queue-saturation.md`, `04-api-memory-pressure.md`, `05-rabbitmq-dlq-triage.md`,
      `06-redis-eviction.md`.
- [ ] `09-log-leak-incident.md`, `10-erasure-job-stuck.md`, `11-data-breach-response.md` with the
      72-hour authority notification path and the tenant notice without undue delay.
- [ ] `08-suspected-cross-tenant-leak.md` with an immediate freeze step.
- [ ] `13-key-rotation.md` for disk-encryption and backup keys (separate key for backups).

### P1
- [ ] `07-llm-provider-outage.md`: confirm no automatic fallback happened, inform the tenant, record.
- [ ] `12-provider-activation.md`: record provider, region, retention, training use, displayed text,
      the tenant_admin confirmation, date and author.
- [ ] Extend `13-key-rotation.md` with per-tenant provider keys.

### P2
- [ ] Add a reindexing runbook for an embedding profile change, including old-vector deletion.
- [ ] Extend `08-suspected-cross-tenant-leak.md` with the Qdrant point-level scoping checks.

### P3
- [ ] `14-move-qdrant-or-observability.md` with the pre-activation checks: DPA, documented and
      validated region, encryption, restricted access, proven erasure.
- [ ] Run a restore exercise and a multi-tenant load test; record both results.

## 5. Rules & constraints

- **Never read document content, prompts, LLM responses, user questions, filenames or emails while
  diagnosing.** Diagnose on identifiers: `tenant_id`, `document_id`, `job_id`, `run_id`,
  `correlation_id`. If a procedure seems to require content, escalate instead.
- Never print or copy a secret into a ticket, a log, or a chat. Refer to variable NAMES.
- Fail closed under pressure: quarantine stays quarantined, an unverified erasure stays open with
  access blocked, an unactivated provider is never used to relieve an outage.
- Keep at least 1 GB of system RAM free; OCR concurrency stays at 1 unless a measurement and an ADR
  say otherwise; CPU priority goes to the API; apply back-pressure above the queue threshold.
- DLQ messages carry references only; a worker must refuse any document that has been deleted.
- A rights request received by the operator is forwarded to the responsible tenant; the one-month
  deadline keeps running.
- No runbook may disable a privacy or security control, widen access, or bypass authentication to
  restore service. Escalate and accept the outage instead.
- Every action that touches tenant data is recorded in the audit log with the operator identity and
  the authorisation that permitted it.

## 6. Definition of Done

- [ ] Runbook follows the skeleton; symptoms, impact, checks, actions, rollback, escalation and
      evidence sections are all present and concrete.
- [ ] Commands and dashboard panels are named exactly; no placeholder steps.
- [ ] Tested at least once, with the test date and the observed duration in the file.
- [ ] Rollback path exists and names the point of no return.
- [ ] No secret, no personal data, no document content anywhere in the file or its examples.
- [ ] Evidence list states what to keep, for how long, and where — consistent with retention tables.
- [ ] Escalation names roles, never individuals.
- [ ] Linked from the alert that triggers it, and from the architecture document it operates.

## 7. Related

- [../compliance/](../compliance/) — deadlines, registers, erasure and breach obligations (spec 08A)
- [../architecture/](../architecture/) — capacity model and deployment units (spec 02A, 11)
- [../adr/](../adr/) — activation decisions for optional components
- [../../infra/](../../infra/) — compose files, alert rules, backup configuration
- [../../evaluation/harness/](../../evaluation/harness/) — leak, log and erasure test suites

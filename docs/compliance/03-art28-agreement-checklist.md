# 03 - Art. 28 processing agreement checklist

> Deployment unit: n-a
> Spec sections: 08A-A
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance, and it is not a
contract.** It is a checklist of what the written agreement between a tenant (controller) and the
operator (processor) must contain before any real document is processed. The agreement itself is
drafted and signed by the parties with legal advice. **[NEEDS-SIGNOFF]** — owner: operator
management and each tenant.

**No real document may be processed under a tenant that has not signed this agreement.** That is
the fail-closed rule for this document; see [`README.md`](README.md) §5.

## 1. Art. 28(3) mandatory clauses

The agreement must be in writing and must bind the processor to all of the following. Each row
needs a clause reference in the signed document, not merely a "yes".

| # | Art. 28(3) requirement | Clause ref | Owner |
|---|---|---|---|
| 1 | Process only on documented instructions from the controller, including for transfers | `<clause>` | **[NEEDS-SIGNOFF]** |
| 2 | Confidentiality obligation on every person authorised to process | `<clause>` | **[NEEDS-SIGNOFF]** |
| 3 | Art. 32 security measures | `<clause>` | **[NEEDS-SIGNOFF]** |
| 4 | No sub-processor without prior specific or general written authorisation; inform of changes and allow objection | `<clause>` | **[NEEDS-SIGNOFF]** |
| 5 | Impose the same obligations on each sub-processor by contract | `<clause>` | **[NEEDS-SIGNOFF]** |
| 6 | Assist the controller in answering subject requests (art. 12–23) | `<clause>` | **[NEEDS-SIGNOFF]** |
| 7 | Assist with art. 32–36: security, breach notification, DPIA, prior consultation | `<clause>` | **[NEEDS-SIGNOFF]** |
| 8 | Notify the controller of a breach **without undue delay** | `<clause>` | **[NEEDS-SIGNOFF]** |
| 9 | Delete or return all personal data at end of service, and delete existing copies unless law requires retention | `<clause>` | **[NEEDS-SIGNOFF]** |
| 10 | Make available the information needed to demonstrate compliance; allow audits and inspections | `<clause>` | **[NEEDS-SIGNOFF]** |
| 11 | Inform the controller immediately if an instruction appears to infringe data-protection law | `<clause>` | **[NEEDS-SIGNOFF]** |

Art. 28(3) also requires the agreement to set out the subject matter and duration of the
processing, the nature and purpose, the type of personal data, the categories of data subjects, and
the controller's obligations and rights. Those are drawn from the tenant's art. 30 record —
[`01-records-of-processing.md`](01-records-of-processing.md) §5.

## 2. Clauses this platform specifically needs

Beyond the statutory minimum, the agreement should state these, because the architecture makes them
concrete and ambiguity here causes real incidents.

1. **Purpose limitation, explicitly.** Processing is limited to the requested analysis, search,
   correction and export. The operator will not train any model on tenant content, will not use it
   for advertising, and will not reuse it between tenants.
2. **Provider mode.** Which of mode A (local), B (tenant's own provider contract) or C (operator's
   platform key) applies, and that no automatic fallback between modes or providers occurs. The
   agreement should record that a provider the tenant has not activated receives nothing.
3. **Sensitivity and provider constraint.** Sensitive content stays on local inference by default;
   an external provider requires an explicit, logged `tenant_admin` decision plus human review.
   See [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md).
4. **Retention.** The tenant sets a finite duration per document type. The agreement should state
   that an unlimited duration is not accepted by the platform, and name
   [`09-retention.md`](09-retention.md) as the register.
5. **Erasure with proof.** The operator reports an erasure as complete only with per-store
   verification; a store that cannot be verified leaves the request open and access blocked. Name
   [`10-erasure.md`](10-erasure.md).
6. **Erasure replay after a restore.** Restoring a backup must not resurrect erased data; the
   erasure register is replayed before the restored copy serves traffic. Name
   [`../runbooks/02-restore-from-backup.md`](../runbooks/02-restore-from-backup.md).
7. **Logging.** No document content, excerpt, prompt, model response, user question, filename or
   email address is written to logs or traces, and this is not disableable in production.
8. **Human review.** Where a result can affect a person, a human review that can change the outcome
   is retained; the agreement should not let the tenant waive a review that art. 22 requires.
9. **Breach notification mechanics.** The contact point, the channel, and what the first notice
   contains — see [`14-breach-register.md`](14-breach-register.md) §4.
10. **Audit.** How an audit is requested, what evidence the operator will produce, and the
    confidentiality protections on it.
11. **Sub-processor change notice.** The notice period and the objection mechanism, consistent with
    [`07-subprocessors.md`](07-subprocessors.md).
12. **End of service.** The return or deletion deadline, the format of any return, and the proof the
    operator will produce.
13. **Self-hosted deployments.** State that the client is controller and operator, that the
    publisher has no access and receives no telemetry, and that this agreement therefore does not
    apply — a different arrangement does. See [`02-role-matrix.md`](02-role-matrix.md).

## 3. Evidence the operator must be able to produce on request

An audit clause is worthless if the processor cannot answer it. The operator should be able to
show, per tenant:

| Evidence | Where it comes from | Exists today? |
|---|---|---|
| The retention policy in force, with durations and no unlimited value | `retention_policies` (`packages/db/migrations/versions/0005_retention.py`) | table exists; **no code writes or reads it** |
| The erasure register and its verification results | `erasure_register` (`packages/db/migrations/versions/0004_rights.py`) | table exists; **no code writes it** |
| The rights requests and their deadlines | `rights_requests` | table exists; **no repository implementation exists** |
| Which provider was activated, in which region, with what retention | `services/api/app/llm/` activation records | activation model exists |
| That logs contain no content | `services/api/app/core/logging/allowlist.py` plus the log-leak test | allowlist and tests exist |
| That an erasure was proven across every store | `scripts/erasure-e2e-test.sh` | script exists, **has never run** |

The "exists today" column is deliberately part of this checklist. An agreement should not promise
evidence the platform cannot yet produce. See [`README.md`](README.md) §4 for the audited state.

## 4. Signing sequence

1. The tenant completes its art. 30 record and chooses a basis and purpose per document type.
2. The operator supplies the current sub-processor list and the DPIA screening.
3. Both parties sign the agreement, with the clause references in §1 filled in.
4. The signature date and the agreement reference are recorded against the tenant.
5. Only then may the tenant's corpus leave quarantine and hold real documents.

Step 5 is the fail-closed point. Until the platform can enforce it from a registered basis rather
than from a client-supplied reference — see
[`04-legal-basis-register.md`](04-legal-basis-register.md) §4 — the enforcement is organisational,
and this document says so rather than pretending otherwise.

## 5. Related

- [`02-role-matrix.md`](02-role-matrix.md) — who is processor for what.
- [`01-records-of-processing.md`](01-records-of-processing.md) — the record that feeds the
  agreement's annexes.
- [`07-subprocessors.md`](07-subprocessors.md) — the authorised list and change notice.
- [`09-retention.md`](09-retention.md) · [`10-erasure.md`](10-erasure.md) ·
  [`14-breach-register.md`](14-breach-register.md)
- [`../spec-index.md`](../spec-index.md) — `08A-A`.

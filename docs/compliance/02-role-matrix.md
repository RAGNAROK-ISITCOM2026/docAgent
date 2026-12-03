# 02 - Role matrix: controller, processor, sub-processor

> Deployment unit: n-a
> Spec sections: 08A-A
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** The role
determinations below are the operator's proposed reading and must be confirmed by the operator and
by each tenant, with legal advice. A role is decided by who determines the purposes and means of a
processing activity — not by what a contract calls the parties, and not by who owns the server.

Getting this wrong is expensive in both directions: a processor that decides purposes becomes a
controller without the notice and basis a controller needs, and a controller that calls itself a
processor has no lawful basis of its own.

## 1. The matrix

**[NEEDS-SIGNOFF]** — owner: operator management plus each tenant's controller contact.

| Situation | Controller | Processor | Sub-processors | Notes |
|---|---|---|---|---|
| Tenant documents: upload, OCR, Document IR, agent analysis, RAG, export | the **tenant** | the **operator** | hosting, backup, externalised observability or vector store, the activated LLM/embedding provider | art. 28 contract required **before any real document** |
| Accounts, authentication, sessions | the **operator** | — | identity component | the operator decides these means for its own service |
| Security and audit journal | the **operator** | — | — | basis to confirm; never used to evaluate people |
| Service operation, capacity, cost accounting | the **operator** | — | hosting | aggregated counters, no content |
| Self-hosted deployment | the **client**, who is also its own operator | — | whatever the client contracts itself | **no publisher access, no telemetry**; the publisher is not a processor because it processes nothing |
| LLM provider, mode A (local) | the tenant | the operator | none — no external recipient | nothing leaves the VPS |
| LLM provider, mode B (tenant's own provider contract) | the tenant | the operator | the provider is the **tenant's** processor, not the operator's | the operator transmits; the tenant holds the DPA and must be shown the provider's stated retention |
| LLM provider, mode C (operator's platform key) | the tenant | the operator | the provider is the **operator's sub-processor** | needs the tenant's authorisation, a DPA, a region, and a transfer analysis |
| A subject request arriving at the operator for tenant content | the tenant | the operator | — | the operator forwards it to the controller tenant and does not decide it |
| Evaluation corpora derived from real documents | the tenant | the operator | — | a separate purpose: needs its own basis and record row |

Joint controllership is **not** claimed anywhere in this matrix. If the operator ever starts
deciding why tenant documents are analysed — for example by introducing cross-tenant analytics or
training — that activity becomes operator-controlled and this matrix is void until rewritten.

## 2. Why the operator is a processor for tenant documents

The tenant chooses the corpus, the document types, the purpose, the legal basis, the retention
period, whether RAG is enabled, and which provider is activated. The operator supplies the means
and executes instructions. That is art. 4(8).

Two consequences the operator cannot wriggle out of:

- The operator may not use tenant content for its own purposes. No training, no advertising, no
  cross-tenant reuse, no product analytics derived from content. Metrics are counters and codes.
- The operator may not decide a subject request about tenant content. It forwards it, assists, and
  documents the forwarding — see [`11-subject-rights-runbook.md`](11-subject-rights-runbook.md) §6.

## 3. Why the operator is a controller for accounts and security

Nobody instructs the operator to keep an audit journal or to authenticate users; the operator does
it to run and defend the service. So the operator needs its own basis, its own notice, and its own
retention period for those records — see [`01-records-of-processing.md`](01-records-of-processing.md)
§4 and [`05-privacy-notice.md`](05-privacy-notice.md).

This split is visible in the code: the audit journal stores a pseudonymous actor reference and a
keyed hash of a truncated network prefix rather than an identity, and the retention horizon is
enforced in-row. See `packages/db/schema/retention.md` rows for `audit_log` (introduced by
`packages/db/migrations/versions/0006_audit_log.py`).

## 4. Sub-processors

A sub-processor is engaged by the **operator** to process tenant personal data. Each one needs the
tenant's authorisation, a written contract imposing the same obligations, a documented region, and
a transfer analysis where it sits outside the EU/EEA. The list is published and tenants are
informed **before** a change, not after:
[`07-subprocessors.md`](07-subprocessors.md).

Candidates by category, to be filled in per deployment: hosting; backup destination; externalised
observability; externalised vector store; the LLM or embedding provider in mode C.

A vendor that only sees ciphertext it cannot read may still be a sub-processor — the question is
whether it processes the data, not whether it understands it. Resolve that per vendor with advice
rather than by assumption. **[NEEDS-SIGNOFF]**

## 5. Role of `platform_admin`

`platform_admin` is an operator role and has **no access to tenant content by default**. Access is
possible only through a tenant-authorised, time-boxed, logged exception. This is a role
determination with a code consequence: `docagent_shared.Role` deliberately excludes
`platform_admin` from the content-reading role set (`services/shared/docagent_shared/context.py:22`
states exactly this), and the ACL predicate in `services/api/app/policy/acl.py` evaluates tenant
isolation before anything else.

An operator employee reading tenant content without that authorisation is a breach, not a support
action — see [`14-breach-register.md`](14-breach-register.md).

## 6. What must exist before a real document is processed

- [ ] This matrix signed by the operator. **[NEEDS-SIGNOFF]**
- [ ] An art. 28 contract signed with the tenant.
      [`03-art28-agreement-checklist.md`](03-art28-agreement-checklist.md) **[NEEDS-SIGNOFF]**
- [ ] The tenant's own art. 30 record started.
      [`01-records-of-processing.md`](01-records-of-processing.md) §5 **[NEEDS-SIGNOFF]**
- [ ] A sub-processor list the tenant has seen and authorised.
      [`07-subprocessors.md`](07-subprocessors.md) **[NEEDS-SIGNOFF]**
- [ ] DPIA screening completed. [`12-dpia-screening.md`](12-dpia-screening.md) **[NEEDS-SIGNOFF]**

## 7. Related

- [`README.md`](README.md) · [`01-records-of-processing.md`](01-records-of-processing.md) ·
  [`03-art28-agreement-checklist.md`](03-art28-agreement-checklist.md) ·
  [`07-subprocessors.md`](07-subprocessors.md) ·
  [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md)
- [`../architecture/README.md`](../architecture/README.md) — trust boundaries behind these roles.
- [`../spec-index.md`](../spec-index.md) — `08A-A`.

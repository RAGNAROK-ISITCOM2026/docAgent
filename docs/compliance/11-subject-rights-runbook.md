# 11 - Subject rights runbook

> Deployment unit: api
> Spec sections: 08A-H, 12
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** It is the
procedure for answering a data subject. The deadlines below are statutory and apply whether or not
the platform supports them — a missing feature does not pause a legal clock. **[NEEDS-SIGNOFF]** for
the identity-verification standard and the refusal wording.

## 1. The rights, and who answers

| Right | Article | Who decides | Platform support today |
|---|---|---|---|
| Access | 15 | the controller (tenant for documents, operator for accounts) | **not implemented** |
| Rectification | 16 | the controller | **not implemented** |
| Erasure | 17 | the controller | state machine only; nothing deletes |
| Restriction | 18 | the controller | **not implemented** |
| Portability | 20 | the controller | **not implemented** |
| Objection | 21 | the controller | **not implemented** |
| Not subject to an automated decision | 22 | the controller | **not implemented** |

For tenant document content the operator is a processor: it **assists and forwards**, it does not
decide. See §6.

## 2. Deadlines

- **One month** from receipt. Implemented as `RESPONSE_DEADLINE`
  (`services/api/app/privacy/rights.py:25`), set when the request is opened, proved by
  `services/api/tests/unit/test_privacy_erasure.py::test_deadline_is_one_month_and_overdue_is_detected`.
- **Extendable by two further months** where the request is complex or numerous — but the subject
  must be told **within the first month**, with the reason. `EXTENDED_DEADLINE` exists
  (`rights.py:26`) and `open_request` accepts an `extended` flag, but **no route can set it**: the
  router (`services/api/app/privacy/router.py:28`) never passes it. There is also no field recording
  the justification or that the subject was told, so the extension is currently unusable as
  specified.
- The clock runs from receipt, not from identity verification. If verification is slow, the clock is
  still running.
- A refusal must also be answered within one month, with reasons and the routes to complain and to a
  judicial remedy.

**Overdue detection** exists (`is_overdue`, `rights.py:132`) but see §8 for the defect that makes it
blind to three request types.

## 3. Identity verification without excessive collection

Verify proportionately to the risk of disclosing to the wrong person. Do **not** collect an identity
document by default.

| Situation | Proportionate check |
|---|---|
| The subject has an account and is signed in | the authenticated session is the verification |
| The subject has an account but cannot sign in | a challenge to the registered contact point |
| The subject has no account, named inside a tenant document | the **tenant** verifies, from its own relationship with the person |
| Doubt remains | ask for the minimum additional element that resolves it, state why, and delete it once the request is closed |

A copy of an identity document, collected and then kept, is itself a new processing activity with its
own basis and retention. The platform stores a **keyed hash** of the contact point used to answer,
not the contact point itself — `rights_requests.subject_contact_hmac`
(`packages/db/migrations/versions/0004_rights.py:10`), whose docstring records the reason: the register must
not become a second copy of the identity it protects.

**[NEEDS-SIGNOFF]** — the verification standard per situation.

## 4. Per-right procedure

### Access (art. 15) and portability (art. 20)

Provide: confirmation of whether data is processed; a copy of the data; the purposes; the categories;
the recipients, including third-country recipients and the safeguard; the retention period; the
rights; the source where not obtained from the subject; and the existence of automated
decision-making with meaningful information about the logic.

Deliver in two forms: a **readable** document and a **structured** export (JSON or CSV) covering the
account, the documents, the findings, the decisions and the providers used. Portability under art. 20
applies only to data the subject provided, where the basis is consent or contract, and only in a
structured, commonly used, machine-readable format.

**Third parties are protected.** Art. 15(4): the right to a copy must not adversely affect the
rights of others. A document naming the requester *and* four other people cannot be handed over
whole. Redact, extract, or provide the information about the requester rather than the document —
and record which approach was taken and why.

The export file and its link follow the export retention: file 7 days, link 15 minutes
([`09-retention.md`](09-retention.md) rows 3–4). Archives live under
`{tenant_id}/privacy/{request_id}/`.

### Rectification (art. 16)

Correct by creating a **new version**, never by editing history. The old value must then be excluded
from RAG and from exports. The platform's version model supports new versions
(`services/api/app/documents/`), but excluding a superseded value from retrieval is **not
implemented**. Rectification also triggers art. 19 notification to recipients —
[`10-erasure.md`](10-erasure.md) §4.

### Erasure (art. 17)

Follow [`10-erasure.md`](10-erasure.md) in full. Access is blocked from the moment the request is
opened. Never report "erased" without per-store proof.

### Restriction (art. 18) and objection (art. 21)

A restricted document is **frozen**: no LLM call, no RAG indexing or retrieval, no export. It may be
stored and read as metadata, nothing more. An objection under art. 21 must be honoured unless the
controller demonstrates compelling legitimate grounds that override the subject's interests — and
for direct marketing there is no balancing at all, the objection is absolute.

The enforcement primitive exists: `AclRecord.frozen` and `FROZEN_DOCUMENT_FORBIDDEN`
(`services/api/app/policy/acl.py:61`, `:82`), proved by
`services/api/tests/unit/test_acl_predicate.py::test_frozen_document_refuses_export_but_allows_metadata_read`.
Nothing sets the flag from a request, so **a restriction currently freezes nothing**.

### Automated decisions (art. 22)

No decision producing legal effects or similarly significantly affecting a person may be taken solely
by automated means, outside the art. 22(2) exceptions. Where any such decision exists the platform
requires:

1. a **real human review that can change the outcome** — not a rubber stamp, not a confirmation
   dialog; the reviewer must have the authority and the information to decide differently;
2. an **explanation** of the logic in terms the person can act on;
3. a route to **contest** the outcome and obtain human intervention.

The Decision Maker selects a workflow. It never grants a permission, never picks a tool outside the
allowlist, and **never removes a human review that policy imposes**. Status: the art. 22 review queue
is a P1 item, not implemented; nothing links a mandatory-review flag to a decision that reaches a
person.

## 5. Where a human review must stand

Independently of art. 22, this platform requires a human review wherever a result can affect a
person, and additionally wherever Sensitive content was sent to an external provider
([`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) §1). Neither link is implemented
today. Both are stated here so that no tenant assumes the platform supplies the review.

## 6. A request that arrives at the operator

1. Record receipt with a timestamp. The clock starts now.
2. Determine whether it concerns operator-controlled data (accounts, security, operations) or tenant
   document content — [`02-role-matrix.md`](02-role-matrix.md).
3. Operator-controlled: the operator answers as controller.
4. Tenant content: **forward to the controller tenant without undue delay**, tell the subject it has
   been forwarded and to whom, and assist the tenant. Do not decide it, and do not refuse it on the
   tenant's behalf.
5. Record the forwarding. Status: **not implemented** — there is no forwarding mechanism or record.

## 7. Limits to state honestly in the answer

- The **audit journal** is retained 12 months under a legal-obligation rationale and is not erased on
  request; the link to the person is broken instead by anonymising the account row. Tell the subject
  this, with the horizon.
- **Backups** are not edited; erasure is applied by replay before any restored copy serves traffic.
  Give the rotation period.
- **Provider-side copies** in modes B and C expire on the provider's schedule. Give the figure.
- **Rights requests and the erasure register** are kept 36 months as the proof that the request was
  answered.

Each is a limit, not a refusal, and stating it is better than an assurance that does not hold. A
blanket "all your data has been deleted" would be false.

## 8. Deadline tracking: the defect and its fix

**The defect (now fixed in code).** `_CHECKLIST_KINDS` in `services/api/app/privacy/rights.py`
listed only erasure, rectification and restriction. An **access**, **portability** or **objection**
request therefore got an empty store checklist, `recompute` returned `completed` for an empty
checklist, and because `is_overdue` excludes completed requests the one-month deadline **could
never fire** for exactly the three request types that require a human to produce something.

Observed before the fix:

```
access       stored=open  api=completed  blocked=False  stores=0
portability  stored=open  api=completed  blocked=False  stores=0
objection    stored=open  api=completed  blocked=False  stores=0
erasure      stored=open  api=open       blocked=True   stores=17
```

**What changed.** `services/api/app/privacy/checklists.py` now gives each of the six rights its own
store list, derived from the retention table, with a per-store comment stating why the right does
or does not reach that store. An access request is not an erasure request, so the lists differ:

| Right | Stores on the checklist | Blocks access while open | Freezes the object |
|---|---|---|---|
| Access (art. 15) | 10 of 18 — searched and exported | no — it is read-only | no |
| Portability (art. 20) | 5 of 18 — provided data only | no | no |
| Rectification (art. 16) | all 18 | yes | no |
| Erasure (art. 17) | all 18 | yes | no |
| Restriction (art. 18) | all 18 | yes | yes |
| Objection (art. 21) | 10 of 18 — derived copies deleted, source frozen | yes | yes |

`recompute` no longer completes an empty checklist: it leaves the request **open**, so an
unconfigured kind reads as unfinished rather than fulfilled. A seventh right added without a
checklist raises instead of completing. The proof bar is right-specific: a read-side right is
proven by a timed search that reports how much it returned (a count of 0 is a legitimate answer,
a missing count is not an answer at all); a mutating right still requires zero residual matches.

**Status: the deadline is now tracked for all six kinds** — `test_every_right_has_a_one_month_deadline_that_can_fire`
in `services/api/tests/unit/test_privacy_rights_checklists.py` asserts it per kind.

**What is still manual.** The checklist is now tracked, but **nothing produces an art. 15 or
art. 20 export yet**: there is no export assembler and no `StoreEraser`/searcher adapter for any
real store, so a human still has to do the work and report each store's result into the request.
The deadline will now correctly show such a request as overdue, which is the intended behaviour —
it is a prompt, not a failure of the tracker.

## 9. Related

- [`05-privacy-notice.md`](05-privacy-notice.md) — what the subject was told, and the rights section.
- [`06-art14-template.md`](06-art14-template.md) — people named inside documents.
- [`10-erasure.md`](10-erasure.md) · [`09-retention.md`](09-retention.md) ·
  [`02-role-matrix.md`](02-role-matrix.md)
- [`../runbooks/10-erasure-job-stuck.md`](../runbooks/10-erasure-job-stuck.md)
- [`../spec-index.md`](../spec-index.md) — `08A-H`, `12`.

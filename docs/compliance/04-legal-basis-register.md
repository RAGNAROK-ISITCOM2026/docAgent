# 04 - Legal basis and purpose register (art. 6, art. 7)

> Deployment unit: api
> Spec sections: 08A-B
> Phase: P0

**Status: requirements and tenant sign-off template. This document is not a claim of compliance.**
The register below is a **template**: the basis and purpose for each document type are chosen by
the tenant as controller, not by the operator and not by this repository. The API can record that
decision; it cannot establish that the decision is lawful. **[NEEDS-SIGNOFF per tenant]** — owner:
the tenant's controller contact.

## 1. The rule

Every document type in a corpus must carry, before any real document is processed:

1. An **art. 6 legal basis**, chosen from the six.
2. A **specific purpose**, written in plain words — "analysis" alone is not a purpose.
3. Where special categories are involved, an **art. 9** condition; for criminal-offence data, an
   **art. 10** basis. See [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md).
4. A **finite retention period**, which belongs to [`09-retention.md`](09-retention.md).

Missing any of 1–3 means the corpus stays blocked in quarantine. That is the fail-closed rule.

## 2. Register template

One row per document type, per tenant. **[NEEDS-SIGNOFF per tenant]**

| Document type | Purpose (specific) | Art. 6 basis | Balancing test if legitimate interests | Special categories | Art. 9/10 condition | Data subjects | RAG enabled | Set by / date |
|---|---|---|---|---|---|---|---|---|
| `<supplier invoice>` | `<extract totals and dates to reconcile accounts payable>` | `<contract>` | n/a | `<none expected>` | n/a | `<supplier contacts>` | `<no>` | `<name / date>` |
| `<employment contract>` | `<locate clauses for a specific internal query>` | `<legal obligation / contract>` | `<attach>` | `<possible — health, union membership>` | `<condition>` | `<employees>` | `<no>` | `<name / date>` |
| `<...>` | | | | | | | | |

The two example rows are **synthetic illustrations of the form**, not recommendations. A tenant that
copies them without doing the analysis has not chosen a basis.

## 3. Choosing a basis — notes, not advice

- **Consent (art. 6(1)(a))** must be free, specific, informed, unambiguous, provable, and
  withdrawable as easily as it was given. Withdrawal stops the processing going forward. Consent is
  rarely appropriate in an employment relationship because of the power imbalance.
- **Contract (b)** covers what is necessary to perform a contract *with the data subject*. A
  contract with someone else does not make a third party's data necessary.
- **Legal obligation (c)** needs the obligation named, and it must bind the controller.
- **Vital interests (d)** and **public task (e)** are narrow; name the instrument.
- **Legitimate interests (f)** requires a documented three-part balancing test: the interest, the
  necessity, and the balance against the subject's rights — attached to the register row. It is not
  available to a public authority for its public tasks.

### The consent lifecycle, if consent is used

| Stage | Requirement | Where recorded |
|---|---|---|
| Collection | specific, informed, unbundled, affirmative act | tenant's own system; `consent_records` is **planned, not implemented** |
| Proof | who consented, to what, when, and the wording shown | `<tenant>` |
| Withdrawal | as easy as giving; takes effect immediately going forward | `<tenant>`, then an erasure or restriction request |
| Consequence | processing stops; existing data is erased or restricted per the tenant's decision | [`10-erasure.md`](10-erasure.md), [`11-subject-rights-runbook.md`](11-subject-rights-runbook.md) |

## 4. The depositor's consent does not cover people inside the document

This is the single most-missed point in document intelligence, so it is stated on its own.

A person who uploads a document consents (or has a basis) for **their own** data. The employees,
patients, suppliers, counterparties and bystanders **named inside** that document have given
nothing. They are data subjects of the tenant's processing, and they need:

- a basis of their own — usually legitimate interests with a balancing test, or a legal obligation,
  never the uploader's consent; and
- information under art. 14, because the data was not obtained from them —
  [`06-art14-template.md`](06-art14-template.md).

A corpus whose register cites "the uploader consented" as the basis for third-party data inside the
documents is misconfigured.

## 5. What the code actually enforces today

Documented plainly, because this register is only as strong as its gate.

**The historical defect.** The gate formerly in force was
`services/api/app/documents/quarantine.py` `evaluate_gate(...)`, which blocks on a boolean
`legal_basis_present` that `services/api/app/documents/router.py` computed as
`bool(legal_basis_ref)` — a client-supplied form field. Any non-empty 1–64 character string
satisfied it. `assert_basis_present` had no caller, no registry existed, and nothing checked that
the reference named a registered basis, that a purpose was recorded, or that it matched the
document type. The fail-closed rule in §1 was therefore **organisational, not technical**.

**What changed.** `services/api/app/privacy/legal_basis.py` implements the register:

- `Art6Basis` — art. 6(1)(a)–(f). There is no `none` and no `other`: an unnamed basis is no basis.
- `Purpose` — analysis, search, correction, export only. A registration naming a forbidden purpose
  (training, fine-tuning, advertising, marketing, profiling, cross-tenant reuse, resale, employee
  evaluation) is refused at construction, not filtered later.
- `LegalBasisEntry` — tenant, document type, opaque `basis_ref`, basis, purposes, registration
  date, consent proof reference, withdrawal date, art. 14 notice reference. Consent without a
  proof reference cannot be constructed (art. 7(1)); a basis with no purpose cannot be constructed.
- `LegalBasisRegistry` — the port, keyed **tenant first**, so another tenant's reference does not
  resolve at all. `resolve_basis` additionally re-checks the tenant on the returned entry, so an
  adapter that ignored the key cannot widen the gate.
- `resolve_basis` / `legal_basis_satisfied` — the gate. It fails closed on: no reference, an
  unresolvable reference, another tenant's reference, a withdrawn entry, consent without proof,
  and a purpose the entry does not cover. Withdrawal stops processing from the recorded moment
  (art. 7(3)).

`privacy/service.py` exposes the upload gate: `assert_upload_allowed(...)` (raises
`corpus_blocked`) and `legal_basis_present(...)` (the boolean supplied to the quarantine gate).
`assert_basis_present` now has a caller —
`assert_upload_allowed` asks it first, so a tenant that has registered nothing is refused with
`no_legal_basis` rather than the narrower "that reference does not resolve".

Tested: `services/api/tests/unit/test_privacy_legal_basis.py`, including that an
arbitrary client string no longer passes, that an empty register blocks every upload, that a
reference is useless across tenants and across document types, and — end to end through the real
quarantine gate — that an unregistered basis leaves the document `QUARANTINED` with
`NO_LEGAL_BASIS`. The error never quotes the reference or any free text.

**Administrative API and durable adapter.** The code now exposes tenant-admin-only
`GET`, `PUT` and `DELETE /api/v1/privacy/legal-basis/{document_type}/{basis_ref}`. Registration
requires an art. 6 basis and at least one permitted purpose, and requires a proof reference for
consent. An exact `PUT` retry is idempotent; another decision cannot overwrite the same reference.
`DELETE` records withdrawal without deleting the row or enabling reactivation. Each API read and
write is tenant-scoped and rechecks the active tenant-admin membership in SQL. The adapter is
wired to `legal_basis_per_document_type` from migration `0016_legal_basis_register`.

The API stores only purpose codes; it does not store or assess the specific plain-language
purpose, a legitimate-interests balancing test, an art. 9 condition or an art. 10 basis. Those
remain in the tenant's supporting register and are not technically verified by this API.
`tests/unit/test_postgres_legal_basis_registry.py` uses a fake connection, and
`tests/transport/test_privacy_legal_basis_routes.py` exercises the HTTP boundary. Neither proves
that this migration or API is deployed against the live database.

**Implementation and deployment boundary.**

1. The upload route resolves the document type from the configured corpus and checks the
   registered entry before processing; it no longer accepts a truthy reference as sufficient.
2. The PostgreSQL adapter and migration `0016_legal_basis_register` exist and are wired in the
   API composition root. Their deployment against the live database is unverified.
3. The upload route resolves `document_type` server-side from the corpus mapping; clients cannot
   select a different document type for the basis check.

**Consequence:** the technical gate is implemented in source, but deployment evidence and
tenant/controller, DPO or lawyer, and operator sign-off remain open. An API entry is not authority
to process real documents until the sign-offs and supporting register in §2 are complete.

## 6. Purpose limitation

Permitted purposes, platform-wide: the requested **analysis**, **search**, **correction** and
**export**. Excluded, without exception:

- training or fine-tuning any model on tenant content;
- advertising or profiling for marketing;
- reuse of one tenant's content for another tenant;
- evaluating, ranking or scoring a person — including the tenant's own users from their activity
  logs (spec `08A-I`);
- any new purpose not written into the register row.

A new purpose is a new processing activity: it needs a register row, an art. 30 update
([`01-records-of-processing.md`](01-records-of-processing.md) §6), and a DPIA re-screening
([`12-dpia-screening.md`](12-dpia-screening.md)).

## 7. Review triggers

A register row must be revisited when the document type changes shape, when RAG is enabled for its
corpus, when the provider mode changes, when a new sub-processor can reach the content, or when the
tenant's underlying contract or legal obligation changes.

## 8. Related

- [`01-records-of-processing.md`](01-records-of-processing.md) ·
  [`03-art28-agreement-checklist.md`](03-art28-agreement-checklist.md) ·
  [`06-art14-template.md`](06-art14-template.md) ·
  [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) ·
  [`09-retention.md`](09-retention.md)
- `services/api/app/privacy/README.md` — the module that owns the gate, and its open items.
- [`../spec-index.md`](../spec-index.md) — `08A-B`.

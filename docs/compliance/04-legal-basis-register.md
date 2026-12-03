# 04 - Legal basis and purpose register (art. 6, art. 7)

> Deployment unit: api
> Spec sections: 08A-B
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** The register
below is a **template**: the basis and the purpose for each document type are chosen by the tenant
as controller, not by the operator and not by this repository. The operator supplies the form and
the fail-closed rule. **[NEEDS-SIGNOFF per tenant]** — owner: the tenant's controller contact.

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

**Specified:** `services/api/app/privacy/service.py:37` defines
`assert_basis_present(registry, tenant_id, document_type)`, which raises `CorpusBlockedError` with
`reason_code="no_legal_basis"` when a registry reports no basis for a document type.

**Implemented and in force:** the gate that actually runs is
`services/api/app/documents/quarantine.py:83`, inside `evaluate_gate(...)`. It blocks on a boolean
parameter `legal_basis_present`, which `services/api/app/documents/router.py:72` computes as
`bool(legal_basis_ref)` from a client-supplied form field.

**Therefore, as of the audit date:**

- `assert_basis_present` has **no caller**. No registry is consulted.
- The gate is satisfied by **any** non-empty 1–64 character string supplied by the uploader. There
  is no check that the reference exists, that it names a registered basis, that a purpose was
  recorded, or that it matches the document type.
- There is no `legal_bases` table and no `LegalBasisRegistry` implementation.

Tested behaviour: `services/api/tests/unit/test_quarantine.py::test_clean_without_legal_basis_stays_quarantined`
and `::test_clean_with_legal_basis_is_accepted` prove the boolean gate works. They do not prove a
basis was registered, because nothing registers one.

**Consequence:** the fail-closed rule in §1 is currently **organisational, not technical**. Until a
registry exists and `assert_basis_present` is wired into the upload path, the tenant's signed
register in §2 is the only thing standing between the platform and a corpus with no basis. The
remediation is listed in `services/api/app/privacy/README.md` §4 as an open P0 item.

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

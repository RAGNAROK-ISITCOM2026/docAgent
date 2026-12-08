# 01 - Records of processing (art. 30)

> Deployment unit: n-a
> Spec sections: 08A-A, 08A-B, 08A-K
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** It defines what
an art. 30 record must contain, supplies a skeleton for the operator's own record, and supplies a
template each tenant fills in as controller. Nothing below asserts that a record has been
completed, reviewed, or accepted by a supervisory authority.

Art. 30 obliges a controller to maintain a record of its processing activities and a processor to
maintain a record of the processing it carries out on behalf of each controller. The two records
are different documents with different content. DocAgent is in both positions depending on the
activity — see [`02-role-matrix.md`](02-role-matrix.md).

## 1. Who writes what

| Record | Who owns it | Art. 30 paragraph | Status |
|---|---|---|---|
| Operator record, processor side (tenant documents) | operator | art. 30(2) | skeleton in §3, **[NEEDS-SIGNOFF]** |
| Operator record, controller side (accounts, security, operations) | operator | art. 30(1) | skeleton in §4, **[NEEDS-SIGNOFF]** |
| Tenant record, controller side (its own corpus) | each tenant | art. 30(1) | template in §5, **[NEEDS-SIGNOFF per tenant]** |

A record is only meaningful once a named person has signed it against a date. The owner column is
the role, not a person: the operator names the individual, the tenant names its own.

## 2. Mandatory content

Art. 30(1), for a controller record:

1. Name and contact details of the controller, any joint controller, the representative (art. 27)
   and the DPO (art. 37) where one exists — see
   [`13-dpo-and-eu-representative.md`](13-dpo-and-eu-representative.md).
2. Purposes of the processing.
3. Categories of data subjects and categories of personal data.
4. Categories of recipients, including recipients in third countries.
5. Transfers to third countries or international organisations, the country, and the safeguard
   relied on — see [`07-subprocessors.md`](07-subprocessors.md).
6. Envisaged retention periods per category — see [`09-retention.md`](09-retention.md).
7. A general description of the technical and organisational security measures.

Art. 30(2), for a processor record, replaces point 2 with "categories of processing carried out on
behalf of each controller" and adds the controller's identity and that of its representative.

A record that omits the retention period or the legal basis is incomplete. In this repository a
missing basis is also meant to have a runtime consequence — the corpus stays in quarantine. See
[`04-legal-basis-register.md`](04-legal-basis-register.md) §4 for what the code actually enforces
today, which is weaker than this document requires.

## 3. Operator record — processor side (skeleton)

**[NEEDS-SIGNOFF]** — owner: operator management. Every angle-bracket placeholder is a decision,
not a default.

| Field | Value |
|---|---|
| Processor | `<operator legal entity, address, registration number>` |
| Processor contact for data protection | `<published contact>`, see [`13-dpo-and-eu-representative.md`](13-dpo-and-eu-representative.md) |
| Controllers served | each tenant, enumerated in the tenant register; an art. 28 contract is required per tenant before any real document, see [`03-art28-agreement-checklist.md`](03-art28-agreement-checklist.md) |
| Categories of processing on behalf of the controller | storage; antivirus scanning; OCR; Document IR extraction; agent analysis; retrieval and RAG where the tenant enabled it; export generation; human review workflow; conversational assistant replies (ADR 0023: unreviewed, sent to the activated provider, proposals only); retention and erasure execution |
| Categories of data subjects | persons named inside tenant documents; the tenant's own users |
| Categories of personal data | document content of unknown composition, therefore to be assumed capable of containing special categories unless the tenant states otherwise; filenames; extracted entities; vectors derived from document content; account identifiers; users' free-text assistant messages and generated replies (unclassified free text, 7 days) |
| Recipients | the activated LLM or embedding provider, per tenant and per mode, see [`07-subprocessors.md`](07-subprocessors.md); the hosting provider; the backup destination; any externalised observability or vector store |
| Third-country transfers | `<none by default — one row per activated external provider, with country and safeguard>` |
| Retention | per [`09-retention.md`](09-retention.md); the tenant sets the document duration and it may not be unlimited; assistant conversations 7 days (row 18) |
| Assistant chat: legal basis and purpose | **open item — not validated.** The operator and each tenant must record the basis and purpose for assistant processing before real use; `contract` is only a proposal in the engineering register |
| Security measures | `<reference only measures actually verified, with date and verifier; see ../architecture/README.md>` |
| Sub-processors | per [`07-subprocessors.md`](07-subprocessors.md), with tenant notice before any change |

## 4. Operator record — controller side (skeleton)

The operator is controller for the data it processes for its own purposes. These activities are not
covered by a tenant's instructions and need their own legal basis.

**[NEEDS-SIGNOFF]** — owner: operator management.

| Activity | Purpose | Categories of data | Basis to confirm | Retention reference |
|---|---|---|---|---|
| Account and membership management | operate the service, authenticate users | account identifiers, role, membership history | `<contract / legitimate interests>` | `users`, `memberships` rows in [`09-retention.md`](09-retention.md) |
| Security and audit journal | detect and investigate abuse, hold evidence | pseudonymous actor reference, action, outcome, keyed hash of a truncated network prefix | `<legal obligation / legitimate interests>` | `audit_log`, 12 months |
| Service operation and capacity | keep the service available | identifiers, counters, codes | `<legitimate interests>` | technical logs, 30 days |
| Billing and provider cost accounting | invoice, control cost | tenant-level counters, no content | `<contract>` | `<to set>` |
| Handling a subject request addressed to the operator | answer it, and forward it to the controller tenant | request metadata, keyed hash of the contact point | `<legal obligation>` | `rights_requests`, 36 months after closure |

User activity data serves security, audit and evidence only. It is never used to evaluate, rank or
score a person — see [`09-retention.md`](09-retention.md) §5 and spec `08A-I`.

## 5. Tenant record — controller template

Each tenant is controller for its own corpus and writes its own art. 30 record. The operator
supplies this template and cannot complete it: only the tenant knows why it processes its
documents.

**[NEEDS-SIGNOFF per tenant]** — owner: the tenant's own controller contact.

```
Controller:                 <tenant legal entity, address>
Representative (art. 27):   <if the tenant is outside the EU/EEA>
DPO (art. 37):              <if appointed; a contact point either way>
Processor:                  <operator legal entity>, under the art. 28 contract dated <date>

Per document type, one block:
  Document type:            <e.g. supplier invoice>
  Purpose:                  <the specific analysis, search, correction or export sought>
  Legal basis (art. 6):     <consent | contract | legal obligation | vital interests |
                             public task | legitimate interests>
  Balancing test:           <required if legitimate interests; attach it>
  Special categories:       <none | art. 9 condition relied on | art. 10 condition>
  Data subjects:            <categories of people named in this document type>
  Personal data:            <categories>
  Recipients:               <internal roles; the activated provider; anyone the export reaches>
  Third-country transfer:   <none | country + safeguard>
  Retention:                <finite duration + the event the clock starts from>
  RAG enabled:              <yes/no — vectors are personal data with the same retention>
  Informing data subjects:  <art. 13 notice | art. 14 template, see 06-art14-template.md>
```

Purposes are limited to the requested analysis, search, correction and export. No training on
tenant content, no advertising, no reuse between tenants. A purpose outside that list is a new
processing activity and needs its own record row, its own basis, and a fresh DPIA screening.

## 6. When a record must be revisited

Any of these invalidates the current record until it is updated:

- A new store, column, provider, region or sub-processor. Also requires rows in
  [`09-retention.md`](09-retention.md) and [`10-erasure.md`](10-erasure.md), an entry in
  [`07-subprocessors.md`](07-subprocessors.md), and a refreshed
  [`12-dpia-screening.md`](12-dpia-screening.md).
- A new document type, or a new purpose for an existing one.
- Enabling RAG for a corpus, because vectors are personal data.
- A change of provider mode (A local, B tenant provider, C platform key).
- An accepted ADR that moves data off the VPS — see [`../adr/README.md`](../adr/README.md).

## 7. Related

- [`README.md`](README.md) — dossier index and the status rule.
- [`02-role-matrix.md`](02-role-matrix.md) — which role applies to which activity.
- [`03-art28-agreement-checklist.md`](03-art28-agreement-checklist.md) — the processor contract.
- [`04-legal-basis-register.md`](04-legal-basis-register.md) — basis and purpose per document type.
- [`09-retention.md`](09-retention.md), [`10-erasure.md`](10-erasure.md) — durations and deletion.
- `packages/db/schema/retention.md`, `packages/db/schema/erasure.md` — the engineering registers these rows must
  agree with.
- [`../spec-index.md`](../spec-index.md) — `08A-A`, `08A-B`, `08A-K`.

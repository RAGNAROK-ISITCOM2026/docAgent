# 07 - Sub-processors: list, region, DPA status, transfer analysis

> Deployment unit: n-a
> Spec sections: 08A-A, 08A-D
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** The table in §2
is the **published register**; every row is `<to be completed>` until a named person records a
signed DPA, a verified region and a transfer analysis. An empty row is not an absence of risk, it
is an unapproved sub-processor. **[NEEDS-SIGNOFF]** — owner: operator management.

This file is cited as the authority by
[`../runbooks/14-move-qdrant-or-observability.md`](../runbooks/14-move-qdrant-or-observability.md)
for DPA status and for tenant notice before a sub-processor change.

## 1. Rules

1. A sub-processor is engaged by the operator to process tenant personal data. It requires the
   tenant's authorisation, a written contract imposing the art. 28 obligations, a documented
   region, and a transfer analysis if it sits outside the EU/EEA.
2. **Tenants are informed before a change, never after.** Notice period: `<to set>`
   **[NEEDS-SIGNOFF]**. The objection mechanism belongs to the art. 28 agreement —
   [`03-art28-agreement-checklist.md`](03-art28-agreement-checklist.md) §1 row 4.
3. This list is **versioned**. Every published version is kept, because it is the evidence of what a
   tenant authorised on a date.
4. No new sub-processor, store, provider or region without, in the same change: a row here, a row in
   [`09-retention.md`](09-retention.md), a row with a verification query in
   [`10-erasure.md`](10-erasure.md), and a refreshed
   [`12-dpia-screening.md`](12-dpia-screening.md).
5. **Proven erasure, not a vendor claim.** A vendor that cannot demonstrate and evidence deletion
   does not satisfy the "erasure proven" column.
6. Mode B is different: the provider is the **tenant's** processor under the tenant's own contract,
   not the operator's sub-processor. It still appears here, marked as such, because the tenant's
   users need to know who receives the content.

## 2. Register

**Version:** `<n>` — **Published:** `<date>` — **Approved by:** `<name>` **[NEEDS-SIGNOFF]**

| # | Category | Vendor | Purpose | Personal data reached | Region | DPA signed | Transfer safeguard | Erasure proven | Status |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Hosting (the VPS) | `<to be completed>` | run every service | all stores | `<country>` | `<no>` | `<n/a or safeguard>` | `<no>` | **[NEEDS-SIGNOFF]** |
| 2 | Backup destination | `<to be completed>` | off-VPS archive | encrypted archives of all stores | `<country>` | `<no>` | `<n/a or safeguard>` | `<no>` | **[NEEDS-SIGNOFF]** |
| 3 | Externalised observability (optional) | `<to be completed>` | logs, metrics, traces | identifiers and codes only — content never | `<country>` | `<no>` | `<n/a or safeguard>` | `<no>` | not activated by default |
| 4 | Externalised vector store (optional, P2) | `<to be completed>` | chunk vectors | **vectors are personal data** | `<country>` | `<no>` | `<n/a or safeguard>` | `<no>` | not activated by default |
| 5 | LLM / embedding provider, mode C | `<to be completed>` | inference on submitted content | document excerpts, prompts | `<country>` | `<no>` | `<n/a or safeguard>` | `<no>` | **[NEEDS-SIGNOFF]** per tenant |
| 6 | LLM provider, mode B | `<tenant's own provider>` | inference | document excerpts, prompts | `<country>` | tenant's contract | tenant's analysis | provider's own policy | the **tenant's** processor |
| 7 | Identity component | `<to be completed>` | authentication | account identifiers, sessions | on the VPS | `<n/a if self-hosted>` | n/a | `<no>` | **[NEEDS-SIGNOFF]** |

Mode A (local inference) adds no row: nothing leaves the VPS, so there is no recipient.

## 3. Per-provider disclosure the tenant must see

Before activating any external provider, and continuously in the Privacy Center, the tenant must
see for that provider: **region**, **stated retention of submitted data**, and **whether submitted
data is used for training**. Those three facts are the minimum; without all three the provider is
not activatable.

| Provider | Region | Stated retention | Trains on submitted data | Source of this statement | Date checked |
|---|---|---|---|---|---|
| `<to be completed>` | `<...>` | `<...>` | `<yes/no>` | `<contractual document reference>` | `<date>` |

**[NEEDS-SIGNOFF]** — a vendor's marketing page is not a source; cite the contractual document.

In mode B the operator cannot change the provider's retention, and must surface the provider's
stated retention in the erasure report rather than claim deletion —
[`10-erasure.md`](10-erasure.md) §5.

## 4. Transfer analysis, per row outside the EU/EEA

One analysis per vendor, attached to its row. Required content:

1. The transfer: who sends what to whom, from where to where, for what purpose.
2. The art. 45–49 instrument relied on: adequacy decision, standard contractual clauses, binding
   corporate rules, or a derogation.
3. An assessment of the destination country's law, in particular government access to data and
   whether an effective remedy exists for a data subject.
4. Supplementary measures where the instrument alone is insufficient: encryption with keys held
   outside the destination, pseudonymisation, data minimisation at source.
5. The conclusion, the date, and who signed it.
6. A re-assessment trigger: a change in the destination's law, in the vendor's own sub-processors,
   or in the categories transferred.

**[NEEDS-SIGNOFF]** — this is a legal assessment, not an engineering one.

## 5. What the platform actually enforces today

This is one of the few areas where code enforces a compliance precondition rather than merely
documenting it, so it is stated precisely.

Pushing anything off the VPS is gated on four recorded facts, and the gate refuses to proceed when
any is missing:

- `OFFVPS_DPA_SIGNED`
- `OFFVPS_REGION`
- `OFFVPS_ENCRYPTION_VERIFIED`
- `OFFVPS_ERASURE_PROVEN`

Enforcement points: `scripts/backup-run.sh:126` (the gate variable list, checked before an archive
leaves the host), `infra/compose/compose.obs-external.yaml:33` (a one-shot preflight that refuses to
start the external observability profile unless all four plus the endpoint variables are set), and
`infra/backup/scope.md:104`. Variable **names** only — the values are operator configuration and
never appear in this repository.

Setting a variable is a human attestation, not a technical proof. It records that somebody says a
DPA is signed; this register is where the signed document is identified. The gate stops an
accidental transfer, not a dishonest one.

**Not enforced today:** nothing checks at runtime that an activated provider appears in this
register, and there is no mechanism that notifies tenants before a change. Both are organisational.

## 6. Change procedure

1. Open the change as an ADR — [`../adr/README.md`](../adr/README.md).
2. Complete the transfer analysis (§4) and the DPIA re-screening
   ([`12-dpia-screening.md`](12-dpia-screening.md)).
3. Add the retention row and the erasure row with a verification query (`db/schema/retention.md`,
   `db/schema/erasure.md`, and [`09-retention.md`](09-retention.md),
   [`10-erasure.md`](10-erasure.md)).
4. Publish the new version of this register and **notify tenants, before the change**.
5. Wait out the notice period and handle objections.
6. Record the four `OFFVPS_*` attestations and verify the preflight refuses without them.
7. Only then activate.

For a concrete walk-through of steps 3–7 see
[`../runbooks/14-move-qdrant-or-observability.md`](../runbooks/14-move-qdrant-or-observability.md).

## 7. Related

- [`02-role-matrix.md`](02-role-matrix.md) — sub-processor versus the tenant's own processor.
- [`03-art28-agreement-checklist.md`](03-art28-agreement-checklist.md) — authorisation and notice
  clauses.
- [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) — which sensitivity may reach
  which provider.
- [`12-dpia-screening.md`](12-dpia-screening.md) · [`10-erasure.md`](10-erasure.md)
- [`../spec-index.md`](../spec-index.md) — `08A-A`, `08A-D`.

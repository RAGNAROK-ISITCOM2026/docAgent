# infra/observability/offvps-checklist.md — the gate before anything leaves this VPS

> Status: **nothing is externalized and no checklist has been completed.** Every row below is
> unchecked. **Fail closed: no checklist, no activation.**
>
> This file is the gate referenced by `../README.md` §5 (move-off-VPS rule),
> [`README.md`](README.md) §5 (off-VPS hosting gate), `scripts/backup-run.sh:126-131`
> (`OFFVPS_GATE_VARS`), `../compose/compose.obs-external.yaml` (fail-closed preflight) and
> [`../backup/scope.md`](../backup/scope.md) §6.

## 1. What this gates

Any component moved off this VPS, and any data transfer to it:

| Component | Data it would hold | Phase |
| --- | --- | --- |
| **Grafana / Loki** | logs and traces: identifiers, codes, durations — never content | P3 |
| **Prometheus** | metrics: aggregates, bounded labels | P3 (already assumed external, [`prometheus/scrape.md`](prometheus/scrape.md) §1) |
| **Qdrant** | **vectors — personal data**, same ACL/retention/erasure as their document | P2 |
| **Object storage** | originals, rendered pages, OCR artifacts, exports | when volume growth or restore time demands |
| **Backup destination** | encrypted archives of every store | **P0 — off-VPS from day one** |

The backup destination is the one that is externalized *by design from the start*, so this
checklist is a **P0 blocker**, not a P3 nicety: `backup-run.sh` refuses to push a single archive
until all four gate variables are recorded.

## 2. The five requirements — all of them, before activation

| # | Requirement | Evidence required | Status |
| --- | --- | --- | --- |
| 1 | **Signed DPA** | Countersigned data processing agreement naming this platform as controller and the host as processor, with sub-processor list and breach-notification terms | [ ] **not done** |
| 2 | **Documented and validated region** | The exact region, in writing, plus adequacy decision or appropriate safeguards if outside the EU/EEA. "EU-ish" is not a region. | [ ] **not done** |
| 3 | **Encryption in transit and at rest** | TLS verified (never `insecure_skip_verify`), at-rest encryption confirmed by the provider *and* independently checked | [ ] **not done** |
| 4 | **Restricted and reviewed access** | Named access list, least privilege, review cadence, MFA, no shared account | [ ] **not done** |
| 5 | **Proven erasure** | A **demonstrated, evidenced deletion** — delete, then re-read and confirm absence. A vendor claim is not proof. | [ ] **not done** |

**Missing any one item means the component stays on the VPS, or the feature stays off.** There is
no partial activation, no "pilot", no "temporary" export while the DPA is in review.

### Why requirement 5 is the one that gets skipped

1–4 are paperwork a vendor will happily supply. **Proven erasure is the only one that requires
you to do something and look at the result**, and it is the one that matters for a subject's
rights: if you cannot delete from the external store and show the delete worked, you cannot
honour an erasure request, and every row in `packages/db/schema/erasure.md` becomes unprovable for that
store.

The proof is the same shape as everywhere else in this project: **delete, re-query, expect
zero.** Record the count. Absence of proof is a failure, not an unverified success.

## 3. Machine-readable gate

`scripts/backup-run.sh` reads four variables; **all must be recorded, and three must be exactly
`true`**:

| Variable | Meaning | Checked how |
| --- | --- | --- |
| `OFFVPS_DPA_SIGNED` | requirement 1 | must be `true` |
| `OFFVPS_REGION` | requirement 2 | must be **non-empty**; the value is the region string |
| `OFFVPS_ENCRYPTION_VERIFIED` | requirement 3 | must be `true` |
| `OFFVPS_ERASURE_PROVEN` | requirement 5 | must be `true` |

An unset variable is recorded as **`unrecorded`** — distinct from `false`. Requirement 4 (access
list) has no variable because an access list is a document and a review, not a boolean; it is
verified in review, §5.

**These are declarations by an operator, not detections.** Setting `OFFVPS_ERASURE_PROVEN=true`
without having run the deletion proof is falsifying a privacy control. The variable exists to
make the claim explicit and attributable, not to make it easy.

## 4. Per-component additions

**Qdrant** — vectors are personal data. Additionally: confirm point deletion by
`tenant_id` + `document_id` works on the external instance, and that it survives a restore plus
erasure replay ([`../backup/jobs/qdrant-snapshot.md`](../backup/jobs/qdrant-snapshot.md)).
Externalize **before** enabling a second embedding profile, a reranker, or a corpus beyond the
benchmarked size.

**Grafana / Loki** — keep only the Alloy collector on the VPS. Confirm the allowlist is enforced
*before* export (it is: `alloy/config.alloy:31-75`), so the external store never receives a field
it should not have. Confirm telemetry retention on the external side matches
[`prometheus/scrape.md`](prometheus/scrape.md) §3 — 30 days, not the vendor's default.

**Object storage** — the single VersityGW volume is the current single point of failure, so
moving it changes the failure mode rather than removing it. Confirm restore time still meets the
recovery objective ([`../backup/restore/runbook.md`](../backup/restore/runbook.md) §5 —
**unmeasured**).

**Backup destination** — `https` or `ssh` only; never loopback, private or metadata addresses;
no credential embedded in the URL. Already enforced statically at `backup-run.sh:420-451`.

## 5. Activation record — empty

Append-only. One row per component, signed off by the platform owner. **An unrecorded
activation did not happen, and a component activated without a row here is a finding.**

| Date | Component | Provider | Region | DPA ref | Erasure proof (date, count) | Access review | Signed off by |
| --- | --- | --- | --- | --- | --- | --- | --- |
| — | *nothing externalized* | — | — | — | — | — | — |

## 6. Related obligations when a row is added

Adding a row is not the end of the change. In the **same** change:

1. Record provider, region and legal basis for the transfer, and **update the DPIA screening**
   (Definition of Done, project rules §8).
2. Add the external store to the retention and erasure tables
   ([`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md),
   [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md)) with its verification query.
3. Publish and version the sub-processor list, and **inform tenants before the change takes
   effect**. No silent change of region or retention policy.
4. Re-run the erasure end-to-end test so the new store is covered
   (`scripts/erasure-e2e-test.sh`).

## 7. Not verified

- No component is externalized. No gate variable is recorded. **[NEEDS-HOST]**, and requirements
  1-2 additionally need a commercial agreement.
- No erasure proof has been attempted against any external store.
- `compose.obs-external.yaml` carries a fail-closed preflight, but it has never run.

## 8. Related

- [`README.md`](README.md) §5 — the off-VPS hosting gate in prose
- [`prometheus/scrape.md`](prometheus/scrape.md) §1 — why the stack is external in the first place
- [`../README.md`](../README.md) §5 — the move-off-VPS decision rule, stated numerically
- [`../backup/scope.md`](../backup/scope.md) §6 · [`../backup/jobs/qdrant-snapshot.md`](../backup/jobs/qdrant-snapshot.md)
- [`../compose/compose.obs-external.yaml`](../compose/compose.obs-external.yaml)
- [`../../docs/runbooks/14-move-qdrant-or-observability.md`](../../docs/runbooks/14-move-qdrant-or-observability.md)

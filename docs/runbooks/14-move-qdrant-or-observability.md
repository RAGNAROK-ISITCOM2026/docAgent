# 14 - Move Qdrant or Grafana/Loki off the VPS
Status: untested
Severity: SEV3

> Deployment unit: qdrant (profile), observability (alloy stays), data
> Spec sections: 09, 10, 11
> Phase: P3 (the move), P0 (the gate that permits it)

**State: written, never executed.** Nothing has been externalised, the off-VPS checklist has never
been completed, and `infra/observability/offvps-checklist.md` is still *planned*. This is a planned
change, not an incident — but it is the change with the widest privacy consequence in the whole
repository, because it is the moment personal data starts leaving the VPS continuously.

Two gates sit in front of it and neither is negotiable: the **capacity trigger** (move when the
contract is breached, not when something feels heavy) and the **off-VPS privacy checklist** (no
checklist, no activation — fail closed).

## Symptoms

Use this when the move-off-VPS trigger has fired. Per `infra/README.md` section 5 and
`infra/capacity/budget.md` section 5, externalise when **any** of these holds for **7 consecutive
days at normal load**:

- host free system RAM below **1024m**;
- the component's peak RSS above its row in the budget table;
- API P95 degraded beyond target **because of** that component;
- its volume's growth projects to fill the disk within **90 days**.

Also use it when enabling Qdrant at all. Since 2026-12-08 the demo VPS runs the local `qdrant`
profile from the ci-cd deploy, with `worker-agent` raised to 1536m for a local embedder: **8320m of
8192m committed**, accepted for that demo box only on a measured ~4 GB of real use, with no RAG
benchmark and no ADR (`infra/capacity/budget.md` §3a). Its volume must be chowned before the first
start (`infra/compose/volumes.md` §3). Anywhere else, Qdrant on this VPS is not a flag you flip.

## Impact

| Scenario | Committed | Free | 1024m floor |
| --- | --- | --- | --- |
| base + `alloy` (`worker-agent` 576m, before 2026-12-08) | 6592m | 1600m | OK |
| base + `qdrant` (768m), same | 7360m | 832m | **VIOLATED** |
| base + `worker-github-docs`, same | 7360m | 832m | **VIOLATED** |
| both, same | 8128m | 64m | absurd |
| base + `alloy` + `qdrant`, `worker-agent` 1536m (demo VPS since 2026-12-08) | 8320m | −128m | **over-committed** |

Order of externalisation, cheapest privacy exposure first:
**Grafana/Loki → Qdrant → VersityGW object storage.** The backup destination is already off-VPS
from day one.

- **Grafana/Loki** — keep only the **Alloy collector** on the VPS. What leaves is telemetry, which
  by contract contains **no** content, prompts, filenames or emails. If the log-leak gate is green
  this is the lowest-risk move; if it is not, you would be exporting a leak
  ([`09-log-leak-incident.md`](09-log-leak-incident.md)).
- **Qdrant** — what leaves is **vectors, and vectors are personal data** with the same ACL,
  retention and erasure as their document. This is a materially bigger decision than moving logs.
  Qdrant is never the source of truth for ACL or versions, which bounds the damage but does not
  make the data less personal.
- Either move creates a **new store and a new transfer**: a retention row, an erasure row, a
  sub-processor list entry and a DPIA screening update, all in the **same change**.

## Checks

Read-only and ordered. Nothing is enabled before every item in step 4 is recorded.

1. **Prove the trigger fired, with data, not with an impression.** Seven consecutive days.
   ```
   scripts/vps-capacity-probe.sh --samples 60 --interval 30 --json
   ```
   The quick default (3 samples, 2s apart) is not a peak measurement — the budget file is explicit
   that a real peak is `--samples 60 --interval 30`. Read `ram-floor`, `unit-within-budget`,
   `committed-total` and `host-profile`; a host that is not 4 vCPU / ~8192m makes the sample
   **incomparable** to the budget table.
2. **Append every measurement to the evidence log.** The probe does this by default to
   `infra/capacity/probe-log.md`; `--no-evidence` exists only for a throwaway run. An unrecorded
   measurement did not happen, and this decision needs an ADR built on recorded numbers.
3. **Consider the honest on-VPS alternative and write down why you rejected it.** For Qdrant the
   re-budget would be `worker-ocr` 1536m → 1024m **and** `web` 768m → 640m, giving 1472m free —
   legitimate **only** if the OCR benchmark shows peak RSS comfortably under 512m of heap, which is
   unlikely for a page-rendering pipeline. Measure before believing it:
   ```
   scripts/ocr-benchmark.sh --help
   ```
4. **Complete the off-VPS privacy checklist — before activation, not after.** Every item, or the
   component stays where it is:

   | Requirement | Recorded where |
   | --- | --- |
   | Signed **DPA** with the destination | `docs/compliance/07-subprocessors.md` |
   | **Documented and validated region** (adequacy decision or appropriate safeguards outside the EU/EEA) | sub-processor entry + transfer analysis |
   | **Encryption in transit and at rest** | the transfer record |
   | **Restricted and reviewed access** | the access list |
   | **Proven erasure** — a demonstrated, evidenced deletion procedure, **not a vendor claim** | the erasure register row |
   | Retention row for the new store | `packages/db/schema/retention.md` |
   | Erasure row + verification query for the new store | `packages/db/schema/erasure.md` |
   | DPIA screening updated | `docs/compliance/12-dpia-screening.md` |
   | Tenants informed **before** the sub-processor change | `docs/compliance/07-subprocessors.md` |

5. **Confirm the compose preflight will actually enforce it.** The `obs-external` profile ships a
   one-shot `obs-external-preflight` (64m / 0.1 cpu) that **refuses to start** unless
   `OFFVPS_DPA_SIGNED`, `OFFVPS_REGION`, `OFFVPS_ENCRYPTION_VERIFIED`, `OFFVPS_ERASURE_PROVEN`,
   `OBS_EXTERNAL_LOKI_ENDPOINT` and `OBS_EXTERNAL_PROM_REMOTE_WRITE_URL` are set. It asserts
   **presence only** and never echoes a value — it is proof an operator recorded the checklist
   outcome, **not** proof the DPA exists. Do not mistake a green preflight for a completed gate.
   ```
   docker compose -p docagent -f infra/compose/compose.yaml \
     -f infra/compose/compose.obs-external.yaml --profile obs-external config
   ```
6. **Confirm the gates that must be green before data leaves.**
   ```
   scripts/log-leak-test.sh --target <staging> --yes --json     # nothing to export but identifiers
   scripts/tenant-leak-test.sh --target <staging> --yes --json
   scripts/erasure-e2e-test.sh --target <staging> --yes --json
   scripts/ci-verify-hardening.sh --json
   ```
7. **Confirm the destination endpoint is safe to call.** HTTPS only; private, loopback,
   link-local, CGNAT, reserved and multicast addresses refused; cloud-metadata hosts refused;
   `.internal` / `.local` / `.svc` refused. The same discipline as
   [`12-provider-activation.md`](12-provider-activation.md). In doubt, refuse.
8. **Confirm egress.** Outbound is closed per unit by default; this move adds exactly one
   destination — the external collector endpoint, or the external Qdrant. Nothing else.

## Actions

Smallest reversible step first.

### A. Grafana/Loki (do this one first)

1. **Record the ADR** naming the trigger, the measurement, the destination, the region and the
   rejected alternative.
2. **Enable the profile with synthetic traffic only**, and let the preflight run:
   ```
   docker compose -p docagent -f infra/compose/compose.yaml \
     -f infra/compose/compose.obs-external.yaml --profile obs-external up -d
   ```
   Expected observation: `obs-external-preflight` completes successfully (it is `restart: "no"`),
   then Alloy starts and ships.
3. **Verify what actually arrives.** Query the external Loki for the window and confirm only
   allowlisted fields are present: `tenant_id`, `user_ref` (pseudonymised), `job_id`, `run_id`,
   `correlation_id`, `service`, `severity`. Expected observation: no content, no filename, no
   email, no prompt. If anything else arrives, stop and treat it as
   [`09-log-leak-incident.md`](09-log-leak-incident.md) — you have just exported a leak.
4. **Keep only Alloy local.** Removing the local Grafana/Loki stack is what frees the memory;
   leaving both running frees nothing.
5. **Re-measure and record.** Expected observation: free RAM above the 1024m floor, and the
   component's row satisfied.

### B. Qdrant

1. **Record the ADR**, including the measurement that justified it and the corpus size.
2. **Prove erasure on the destination before any real vector goes there.** Create a synthetic
   collection, write points, delete them filtered by `tenant_id` + `document_id` — **real point
   deletion, never a soft flag** — and confirm a filtered count of 0. Keep that evidence; it is the
   "proven erasure" item, and a vendor claim does not substitute for it.
3. **Add the store rows in the same change**: `packages/db/schema/retention.md` and
   `packages/db/schema/erasure.md`, with a verification query that begins `select count` / a filtered point
   count. `scripts/migrate-check.sh` requires the revision id in both files, and
   `scripts/erasure-e2e-test.sh` enumerates the register so an omission fails loudly.
   ```
   scripts/migrate-check.sh --json
   scripts/erasure-e2e-test.sh --list-stores
   ```
4. **Point the application at the external endpoint by variable NAME** (`QDRANT_URL`) and stop the
   local `qdrant` profile. Expected observation: free RAM returns to the base-stack figure, and
   retrieval works against the external instance with the `tenant_id` filter enforced.
5. **Re-index only documents whose RAG the tenant enabled.** Nothing else goes into the index.
6. **Delete the local vectors after the external index is verified** — they are personal data and
   must not linger as an unregistered copy. Expected observation: the local volume no longer holds
   points for the migrated collections, and the erasure verification for the old store returns 0.
7. **Re-run the leak and erasure gates against the new topology.** Expected observation: green,
   including the inter-tenant retrieval cases.

### Never

- Never enable an optional profile by flipping a flag without the re-budget; the compose files
  deliberately do **not** shrink another unit silently.
- Never externalise with the checklist incomplete, "pending a DPA", or on a vendor's assurance.
- Never run an unmeasured reranker or a second embedding profile locally.
- Never send real data to the destination as the first test.

## Rollback

| Action | How to undo |
| --- | --- |
| A1 / B1 — the ADR | Supersede it with a new one; do not delete it |
| A2 — profile enabled | `docker compose --profile obs-external down`; Alloy returns to the local sinks. Already-shipped telemetry stays at the destination |
| A4 — local stack removed | Bring it back; retention gaps for the interval remain |
| B4 — external Qdrant in use | Point `QDRANT_URL` back and re-enable the local profile — but only if the local vectors still exist, and that breaks the floor again |
| B6 — local vectors deleted | **Not reversible**; re-index from the documents whose RAG is enabled |

**Point of no return: the first real log line or the first real vector that leaves the VPS.** At
that moment personal data is held by a sub-processor in another region under its own retention
policy. Shutting the transfer off afterwards is forward-looking only: you then depend on the
destination's deletion procedure — which is exactly why "proven erasure" is a **pre**-activation
requirement and not a follow-up task.

Secondary: **deleting the local vectors (B6)** removes the ability to fall back; re-indexing is
possible but is a batch job on a VPS that was already short of memory.

Third, and easy to overlook: once tenants have been informed of a sub-processor change, the change
is public. Reversing it is another notification, not a quiet revert.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| Any checklist item missing or unprovable | DPO — **do not activate**, fail closed | which item, and what evidence is missing |
| Content, a filename or an email arrives at the external sink | security + DPO, **SEV1** | [`09-log-leak-incident.md`](09-log-leak-incident.md); the data has crossed to a sub-processor |
| Erasure cannot be demonstrated on the destination | DPO — the move is refused | the deletion test result; a vendor claim is not proof |
| Retrieval returns unscoped points from the external Qdrant | security + DPO, SEV1 | [`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md) |
| The floor is still breached after the move | platform owner | probe JSON before/after; the next component in the order is VersityGW |
| A proposal to enable `qdrant` locally without a re-budget | platform owner — refuse | the arithmetic above; it needs an ADR and a re-derived budget table |
| A region or retention policy changes at the destination | DPO, SEV2 | no silent change of region or retention is permitted; tenants are informed |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- The **7-day measurement series** proving the trigger, appended to `infra/capacity/probe-log.md`,
  and the `scripts/vps-capacity-probe.sh --samples 60 --interval 30 --json` runs before and after.
- The ADR: trigger, measurement, destination, region, rejected alternative, author, date.
- The completed off-VPS checklist with, per item, **where the evidence is held** — signed DPA
  reference, region and its validation, encryption in transit and at rest, the access list and its
  review date, and the **erasure demonstration result**.
- The synthetic erasure proof on the destination: the filter used and the resulting **count of 0**.
- The new retention and erasure rows, and the revision id citing them in both files.
- The sub-processor list entry, the transfer analysis, the DPIA screening update, and the record
  that tenants were informed **before** the change.
- `log-leak-test`, `tenant-leak-test`, `erasure-e2e-test`, `ci-verify-hardening` JSON before and
  after.
- The allowlisted-field verification at the external sink: which fields arrived, by **name**.
- Free RAM and per-unit peak RSS after the move, and the updated `infra/capacity/budget.md` total.

Retention: the ADR and the checklist are kept for the life of the transfer plus the sub-processor's
contractual retention; capacity measurements stay permanently in `infra/capacity/`. **Identifiers,
field names, counts and dates only** — never a log value, never a vector payload, never a key
value.

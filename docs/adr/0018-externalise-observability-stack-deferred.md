# 0018 - Externalising the Grafana/Loki stack deferred behind a measurement and a transfer gate
Status: proposed
Date: 2026-12-03
Deciders: architecture owner, infra-ops, privacy officer, security reviewer
Spec sections: 02A, 10, 11, 14
Phase: P3

> **This decision is DEFERRED, not accepted.** Moving the observability backend off the VPS is
> neither adopted nor rejected. The gate below is what would settle it, and part of that gate is
> resolving a contradiction in the source — recorded at the end of this file.

## Context

Section 10 describes the pipeline — structured JSON logs and OpenTelemetry from Next.js, FastAPI and
the workers, through Alloy, into a Grafana stack — and notes that Loki *"peut être externalisé"*,
adding: *"Sur VPS contraint, héberger Loki/Grafana à l'extérieur ou activer une collecte légère."*
Section 11 budgets it as *"Collecte légère ou stack externe"* with the warning *"Éviter de surcharger
le VPS"*. Section 14 lists *"Grafana stack externalisée si le VPS est serré"* under P3.

Then section 10 attaches the condition that makes this a privacy decision rather than a capacity one:
*"Grafana, Loki, Qdrant, stockage ou backup hors VPS : DPA signé, région documentée et validée,
chiffrement, accès restreint et effacement prouvé avant activation."*

That condition is not boilerplate. Logs and traces are personal data even under this repository's
strict rules, because what survives the allowlist is pseudonymous identifiers — `tenant_id`,
`user_id`, `job_id`, `run_id`, `correlation_id`, `trace_id` — and pseudonymous data is still personal
data. Sending them to an external backend is a transfer to a recipient, with a region, a retention
period and an erasure obligation, for a store whose contents accumulate continuously.

The allowlist is what keeps the exposure bounded, and it is *implemented*:
[`../../services/api/app/core/logging/allowlist.py`](../../services/api/app/core/logging/allowlist.py)
is an allowlist rather than a denylist — a field whose name is not listed is **dropped**, not
truncated and not renamed — and its docstring states the point of the design: that is *"what makes
'we never log document content' a property of the code rather than a promise"*, with
`redaction.py` as a second net over the values that do pass. Section 10's prohibition is absolute and
**not disableable in production**: no API keys, cookies, document content or excerpts, prompts, LLM
responses, user questions, filenames or emails. An LLM trace carries identifiers, model, token count,
duration, cost and error code — nothing else.

Locally, what exists is the light collection section 10 prefers: Alloy with
[`../../infra/observability/alloy/config.alloy`](../../infra/observability/alloy/config.alloy), plus
two compose overlays —
[`../../infra/compose/compose.observability.yaml`](../../infra/compose/compose.observability.yaml)
for a local stack and
[`../../infra/compose/compose.obs-external.yaml`](../../infra/compose/compose.obs-external.yaml) for
shipping to an external one. The externalisation path is *prepared*; nothing is deployed, and the
measurement that would justify taking it has not been recorded.

## Decision

Observability stays on the VPS as light local collection through Alloy; moving the Grafana/Loki
backend off the host is deferred until the gate below is met.

### Gate

A superseding ADR may externalise the backend only with all of the following recorded:

1. **A measurement, not an impression.** Observed RSS of the local observability components and the
   resulting free-RAM margin, against
   [`../../infra/capacity/budget.md`](../../infra/capacity/budget.md) and
   [`../../infra/capacity/thresholds.md`](../../infra/capacity/thresholds.md), with observations
   logged in [`../../infra/capacity/probe-log.md`](../../infra/capacity/probe-log.md) by
   [`../../scripts/vps-capacity-probe.sh`](../../scripts/vps-capacity-probe.sh). "The VPS is tight"
   must mean a number that breached a threshold.
2. **A signed DPA** with the destination operator, and its addition to the published sub-processor
   list, with tenants informed before the change — section 08A-A requires information before a
   sub-processor change, not after.
3. **A documented and validated region.** Outside the EU/EEA, an adequacy decision or appropriate
   safeguards under section 08A-D.
4. **Encryption** in transit and at rest at the destination, with access restricted and the access
   policy written down.
5. **Proven erasure** at the destination: a retention period that matches the 30-day period the
   retention table sets for logs and traces, and evidence that deletion actually occurs — section 10
   says *"effacement prouvé avant activation"*, and section 08A-G forbids reporting erasure without
   proof.
6. **A log-leak test passing against the external pipeline**, not only against the local one. A
   synthetic personal-data value must not appear anywhere in the destination:
   [`../../scripts/log-leak-test.sh`](../../scripts/log-leak-test.sh),
   [`../../services/worker-agent/tests/test_log_leak.py`](../../services/worker-agent/tests/test_log_leak.py).
   This is the condition most likely to fail, because an external backend may add its own enrichment,
   index raw lines, or retain a debug buffer nobody configured.
7. **A DPIA screening update**, since this is a new transfer of personal data.
8. **An alerting path that survives the move**, so losing the external backend does not mean losing
   the ability to detect an incident — including the incidents in
   [`../runbooks/09-log-leak-incident.md`](../runbooks/09-log-leak-incident.md) and
   [`../runbooks/11-data-breach-response.md`](../runbooks/11-data-breach-response.md).

## Options rejected

- **A full local Grafana/Loki/Prometheus stack as the default** — the overlay exists for development,
  but as a production default on 8 GB it competes with the API and the OCR worker for the memory the
  capacity policy protects. Section 11 says plainly: avoid overloading the VPS with heavy monitoring
  containers.
- **Externalising now, before the measurement** — would add a sub-processor and a transfer to solve a
  capacity problem nobody has demonstrated. If the margin is adequate, the compliance cost buys
  nothing.
- **No observability at all to save memory** — would make section 10's required measurements
  impossible and leave the P50/P95/P99, peak RSS, pages-per-minute, error-rate and provider-cost
  obligations of section 11 unmet. It would also remove the only mechanism that would detect a log
  leak. Observability is a control, not an overhead.
- **Relaxing the log allowlist so an external backend is more useful** — refused outright. Section 10
  is not disableable in production, and a richer log line is exactly how document content would reach
  a third party. If an external backend needs more context to be useful, that is an argument against
  the backend, not against the allowlist.
- **Shipping to an external backend without a DPA, "because logs are only identifiers"** —
  pseudonymous identifiers are personal data. The DPA is not waived by the data being terse.

## Consequences

**Easier.** The VPS keeps its memory margin and the data stays on one host, so there is no transfer
analysis, no sub-processor and no external retention to prove. Alloy's footprint is small and the
externalisation path is already prepared as an overlay, so the decision stays reversible in both
directions.

**Harder.** Light local collection means shorter local retention and less dashboard capability than a
full stack, so some investigations will be more awkward — a trade the capacity policy is making
deliberately. There is also no off-host copy of logs, which matters in exactly one scenario worth
naming: if the VPS itself is compromised or lost, the logs needed to investigate are on the host under
investigation. That is a genuine argument *for* externalisation, and it belongs in the superseding
ADR's context rather than being quietly forgotten here.

**Must now be watched.**
- Free RAM margin and per-unit RSS — gate condition 1 is a standing measurement, not a one-off.
- Log volume growth, which is the leading indicator that local retention is about to become the
  binding constraint.
- The 30-day retention on logs and traces actually applying locally.
- That the allowlist still drops unknown fields, and that no new field has been added to it without
  review.

## Compliance impact

Deferring adds **no sub-processor, no transfer and no DPIA screening change**.

Logs and traces are already a store in their own right: the retention table gives them 30 days, and
the erasure table records that **no content is stored** and that pseudonymised identifiers are deleted
at term — *"Logs et traces — aucun contenu stocké ; identifiants pseudonymisés supprimés à échéance"*.
See [`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py),
[`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) and
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md).

Section 10 requires an automated test that injects a fictitious personal-data value and **fails** if
it appears in logs or traces. That test is the evidence for the central claim of this ADR, and gate
condition 6 extends it to any external destination.

Externalising would make the destination operator a further processor of the operator, with the full
path in the gate above completed before activation — and, by the ADR rules in
[`README.md`](README.md), a record of its own, since it moves data off the VPS.

## A contradiction in the source, recorded rather than resolved

The source places externalisation in two different places at once.

Section 02A's deployment-unit table describes the observability unit as *"Alloy local ;
Grafana/Loki/Prometheus externes au départ"* — external **from the start** — with the rationale
*"Garder la marge mémoire et éviter les conteneurs de monitoring lourds"*. Section 14 lists *"Grafana
stack externalisée si le VPS est serré"* as a **P3** item, and section 10 frames it as conditional
(*"peut être externalisé"*, *"Sur VPS contraint"*).

So one section treats the external stack as the launch default and another treats it as a later,
conditional step — while section 10 attaches to it a DPA, region, encryption, access and proven-erasure
gate that cannot plausibly be a launch default, since it must be completed *before* activation.

This ADR resolves the tension in the only direction the gate permits: light local collection now,
externalisation only through the gate. Which reading the source intended is itself gate condition 0 —
settle it explicitly in the superseding ADR rather than inheriting the ambiguity. The source is
read-only and is not edited to match.

## Verification

While this ADR stands:
- [`../../infra/observability/README.md`](../../infra/observability/README.md) and
  [`../../infra/observability/alloy/config.alloy`](../../infra/observability/alloy/config.alloy) —
  what is collected, and what is not.
- [`../../services/api/app/core/logging/allowlist.py`](../../services/api/app/core/logging/allowlist.py)
  and [`../../services/api/app/core/logging/README.md`](../../services/api/app/core/logging/README.md)
  — the allowlist and the redaction net.
- [`../../scripts/log-leak-test.sh`](../../scripts/log-leak-test.sh),
  [`../../services/worker-agent/tests/test_log_leak.py`](../../services/worker-agent/tests/test_log_leak.py)
  and [`../../services/worker-ocr/tests/test_log_hygiene.py`](../../services/worker-ocr/tests/test_log_hygiene.py)
  — the injected-value tests.
- [`../../scripts/vps-capacity-probe.sh`](../../scripts/vps-capacity-probe.sh) — the measurement gate
  condition 1 depends on.
- [`../runbooks/14-move-qdrant-or-observability.md`](../runbooks/14-move-qdrant-or-observability.md) —
  the move procedure, if the gate is ever met.

## Related

- [`0005-qdrant-optional.md`](0005-qdrant-optional.md) — the other component section 10 gates the
  same way
- [`0002-versitygw-over-minio-aistor.md`](0002-versitygw-over-minio-aistor.md) — the same gate for an
  off-VPS backup destination
- [`0011-litellm-deferred.md`](0011-litellm-deferred.md) — the same gate pattern for a dependency
- [`0008-six-to-eight-deployment-units.md`](0008-six-to-eight-deployment-units.md) — observability as
  a deployment unit
- [`../compliance/README.md`](../compliance/README.md) — sub-processors and transfers (spec 08A-A,
  08A-D)

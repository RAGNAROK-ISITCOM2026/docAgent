# infra/observability — Logs, metrics, traces and the logging prohibition

> Deployment unit: observability
> Spec sections: 10, 08A, 11, 13
> Phase: P0 (JSON logs, allowlist, log-leak test, VPS health), P1-P2 (cost, agent, RAG dashboards), P3 (external stack)

## 1. Responsibility

This folder defines the telemetry pipeline and, more importantly, the hard limits on what may
enter it. Observability on DocAgent is a privacy surface: logs and traces are the easiest place
for document content to leak. The pipeline is therefore allowlist-based, the prohibition is not
disableable in production, and an automated test proves it.

Pipeline: **Next.js / FastAPI / workers -> JSON logs + OpenTelemetry -> Alloy collector ->
Grafana stack (Loki, Prometheus, Grafana; Tempo optional)**.

**Owns**
- Collector configuration and the field allowlist applied before anything is shipped.
- Dashboard definitions and alert rules.
- The metric catalogue each unit must expose.
- The off-VPS hosting checklist for Grafana / Loki / Qdrant / storage / backup.

**Does not own**
- Emitting the logs — each service owns its logger, bound to the allowlist here.
- Per-unit resource limits — `infra/compose/`.
- Backup of telemetry data — `infra/backup/`.
- Evaluation metrics and test sets — `evaluation/`.

## 2. Planned structure

`[x]` exists · `[ ]` planned. Nothing here has processed a real record.

```
infra/observability/
  README.md                   # this file
  allowlist.json        [x]   # THE single definition services import; the collector enforces it
  alloy/
    config.alloy        [x]   # receive OTLP + JSON logs, drop non-allowlisted fields, ship
    allowlist.md        [x]   # the JSON log schema + the only permitted fields, with rationale
    redaction.md        [x]   # drop rules applied before any export leaves the VPS
  prometheus/
    scrape.md           [x]   # targets, intervals, retention; why no server runs on-VPS
    rules/
      vps.rules.yaml    [x]   # RAM floor, per-unit RSS, disk, backup health, collector health
      queue.rules.yaml  [x]   # queue depth, DLQ growth, back-pressure, consumer lag
      api.rules.yaml    [x]   # error rate, auth-denied + ACL-refusal spikes, privacy jobs
      cost.rules.yaml   [ ]   # P1: provider spend vs tenant budget (no emitter exists yet)
  grafana/
    dashboards/
      vps-health.json       [x] # 1. RAM/CPU/disk, free-RAM floor, per-unit RSS
      ocr-performance.json  [ ] # 2. P1: pages/min, per-page duration, needs_review rate
      agent-workflow.json   [ ] # 3. P1: run states, retries, human override rate
      llm-cost-latency.json [ ] # 4. P1: provider cost, latency, error codes, fallback rate
      rag-retrieval.json    [ ] # 5. P2: hit rate, MRR/NDCG, citation accuracy, Faithfulness
      security-audit.json   [x] # 6. auth denied, ACL refusals, erasure jobs, admin access
  tests/
    log_leak_test.md    [x]   # spec for scripts/log-leak-test.sh; its drivers remain unbound
  offvps-checklist.md   [x]   # DPA, region, encryption, access, proven erasure
```

`allowlist.json` is the data; [`alloy/allowlist.md`](./alloy/allowlist.md) is its reasoning.
**No drift check binds `config.alloy`'s three `keep_keys` lists to `allowlist.json`** — a
file-level gap, not a host one.

**No API latency alert is defined**, deliberately: [`../capacity/thresholds.md`](../capacity/thresholds.md)
§7 records that every P95 target is still `TODO(measure)`, and an alert without a measured target
either never fires or fires constantly.

## 3. Interfaces & contracts

**Inbound** — services write structured JSON to stdout and export OTLP traces/metrics to
`OTEL_EXPORTER_OTLP_ENDPOINT`. Every record carries `tenant_id`, `user_ref` (pseudonymized),
`job_id`, `run_id`, `correlation_id`, `service`, `severity`.

**Outbound** — Alloy ships to Loki (logs), Prometheus (metrics) and optionally Tempo (traces),
local or external. Nothing leaves the VPS before the allowlist and redaction stages have run.

**Metrics to expose** (per spec 10 and 13):
- Host: CPU, RAM, free system RAM, disk usage and growth, per-unit RSS.
- API: request rate, P50/P95/P99 latency, error rate, auth-denied count, ACL-refusal count.
- Queues: queue depth per queue, consumer lag, retry count, DLQ size, back-pressure active.
- OCR: pages per minute, duration per page, peak RSS per job, `needs_review` page rate, CER/WER
  from the benchmark corpus.
- Agents: run success/failure, retries, timeouts, tool-call rejections by the broker, human
  override rate.
- LLM providers: token count, duration, cost, error codes, fallback rate, budget consumption.
- RAG: retrieval hit rate, MRR/NDCG, citation accuracy, Faithfulness, insufficient-evidence rate.
- Privacy: open rights requests, erasure jobs by state, retention-purge job success.

**Alert on**: free system RAM below 1 GB; per-unit RSS above budget; API P95 above target; error
rate above threshold; queue depth above the back-pressure threshold; DLQ growing; OCR job
duration above cap; provider spend above tenant budget; retention purge failed; erasure job stuck
or failed; auth-denied or ACL-refusal spike; log-leak test failing.

**Agentic AI and user-activity metrics are aggregated only, never per person** (spec 08A-I, 13);
nominative audit log access is restricted to the `auditor` role and is itself logged.

## 4. Implementation plan

### P0
- [x] Define the JSON log schema and the field allowlist; ship the allowlist as configuration the
      services import, so there is one definition.
- [x] Configure Alloy to drop every field not on the allowlist, before export.
- [ ] Pseudonymize user identifiers at the emission point, not at the collector.
- [x] Build the **VPS health** and **security & audit** dashboards.
- [ ] Implement `scripts/log-leak-test`: inject fictitious personal data through upload, OCR, an
      agent run and an export, then fail if any token appears in logs, traces or metric labels.
- [x] Wire `vps.rules.yaml`, `queue.rules.yaml` and `api.rules.yaml` alerts.
- [x] Set telemetry retention: logs and technical traces 30 days; audit and security log 12 months.

### P1
- [ ] Build **OCR performance**, **Agent workflow** and **LLM provider cost/latency** dashboards.
- [ ] Emit LLM trace spans restricted to identifiers, model, token count, duration, cost and
      error code; add a unit test asserting no prompt or response field exists on the span.
- [ ] Wire `cost.rules.yaml` against per-tenant budgets.

### P2
- [ ] Build the **RAG retrieval quality** dashboard from the evaluation test set.

### P3
- [ ] Externalize the Grafana stack; complete `offvps-checklist.md` before activation.
- [ ] Add Tempo if trace volume justifies it and memory allows.

## 5. Rules & constraints

**The logging prohibition, in full.** Never log API keys, cookies, document content or excerpts,
prompts, LLM responses, user questions, filenames, or emails. **This rule is not disableable in
production** — there is no debug flag, no environment override, no "temporary" switch. A verbose
mode may add timing and identifiers, never content.

- **LLM traces carry only**: identifiers, model, token count, duration, cost, error code.
- **User identifiers are pseudonymized** in logs and traces; the mapping lives in PostgreSQL, not
  in the telemetry store, and is removed on erasure.
- **Allowlist of permitted fields; everything else is dropped.** A new field is added by editing
  `allowlist.md` in a reviewed change — a service cannot opt a field in on its own.
- **An automated test injects fake personal data and fails if it appears** in logs, traces, or
  metric labels. It runs in CI on every change and is a release gate.
- Metric labels are low-cardinality identifiers only: no filename, no email, no document title,
  no free text. High-cardinality labels are a leak and a cost problem at once.
- Filenames are personal data here: reference documents by `document_id` and `version_id`.
- Error reports and stack traces are scrubbed: no request body, no query parameter values, no
  document bytes.
- Aggregated metrics only for user activity, with a minimum population threshold; no per-employee
  scoring or ranking.
- On the constrained VPS keep only the Alloy collector local; host Loki/Grafana outside or run
  light collection.

**Off-VPS hosting gate.** Hosting Grafana, Loki, Qdrant, object storage or backups outside this
VPS requires, **before activation**: a signed DPA; a documented and validated region (adequacy
decision or appropriate safeguards outside the EU/EEA); encryption in transit and at rest;
restricted and reviewed access; and **proven erasure** — a demonstrated, evidenced deletion
procedure, not a vendor claim. Missing any item means the component stays on the VPS or the
feature stays off. Fail closed. Sub-processors are published, versioned, and tenants are informed
before a change.

## 6. Definition of Done

- [ ] Log schema, allowlist and dashboard set documented and versioned.
- [ ] Tests: log-leak test, LLM-span field test, metric-cardinality test, alert-rule unit tests,
      allowlist-drop test on the collector config.
- [ ] Every log line carries `correlation_id` / `run_id` and no personal data.
- [ ] Retention set per stream; collector memory and queue limits set.
- [ ] Metrics and acceptance evidence: the six dashboards populated with real data.
- [ ] Operator doc: how to read each dashboard, respond to each alert, and roll back a collector
      change.
- [ ] Retention and erasure tables updated for every new telemetry store.

## 7. Related

- [`../README.md`](../README.md) — capacity contract and move-off-VPS rule
- [`../compose/README.md`](../compose/README.md) — the observability unit and its profiles
- [`../backup/README.md`](../backup/README.md) — off-VPS destination and erasure replay
- [`../../scripts/README.md`](../../scripts/README.md) — log-leak and capacity-probe scripts
- Spec: 10 (observability), 08A (privacy, pseudonymization, sub-processors), 11 (VPS), 13 (metrics)

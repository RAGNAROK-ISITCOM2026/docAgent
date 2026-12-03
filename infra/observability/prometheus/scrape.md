# infra/observability/prometheus/scrape.md — targets, intervals, retention, and where the server runs

> Status: **specified, never scraped.** No service exposes a metrics endpoint yet and no
> Prometheus server exists.

## 1. There is no Prometheus server on this VPS, and that is the design

`../../capacity/budget.md` §2 budgets **one** observability process: `alloy` at 192 MB. There is
no row for Prometheus, Loki, Grafana or Tempo, and the steady-state total is already 6592 MB of
8192 MB with a 1024 MB floor — **576 MB of headroom**. A local Prometheus with 30 days of
retention does not fit in 576 MB alongside its own WAL and query memory, and `../README.md` §5
says it plainly: *keep only the Alloy collector local.*

So this file is **the contract the external stack implements**, not an on-VPS deployment:

| Component | Where | Budget |
| --- | --- | --- |
| Alloy collector | **on-VPS** | 192 MB / 0.25 CPU, `oom_score_adj 800` |
| Prometheus (storage + rules + alerting) | **off-VPS** | not this VPS's budget |
| Loki, Grafana, Tempo | **off-VPS** | not this VPS's budget |

Alloy pushes; it does not store. `prometheus.remote_write` → `OBS_EXTERNAL_PROM_REMOTE_WRITE_URL`,
`loki.write` → `OBS_EXTERNAL_LOKI_ENDPOINT`. Both default to loopback so that a mis-deploy sends
telemetry **nowhere** rather than somewhere unvetted.

**Off-VPS hosting is gated.** Shipping a single record off this VPS requires the checklist in
[`../offvps-checklist.md`](../offvps-checklist.md) — signed DPA, documented region, encryption,
restricted access, **proven erasure**. Fail closed: no checklist, telemetry stays local and
unexported.

### The interim, until the external stack exists

Alloy's defaults point at loopback. With nothing listening, metrics are **collected and
discarded**. That is deliberate and it is not a silent failure: `DocAgentCollectorExportFailing`
(§4) fires once a server exists, and until then the operator is told that observability is a
known gap rather than shown an empty dashboard that implies health.

## 2. Scrape targets

Pull targets live on the private `docagent-internal` network. **None is published**; only
`edge-auth` publishes a port, and `/metrics` is never on it.

| Target | Path | Port | Interval | Notes |
| --- | --- | --- | --- | --- |
| `api` | `/metrics` | 8000 | 15s | request rate, latency histogram, auth-denied, ACL-refusal |
| `web` | `/metrics` | 3000 | 30s | BFF only; no OCR, no RAG |
| `worker-ocr` | `/metrics` | 9100 | 30s | pages/min, per-page duration, peak RSS, `needs_review` rate |
| `worker-agent` | `/metrics` | 9100 | 30s | run states, retries, tool-call rejections, provider cost |
| `rabbitmq` | `/metrics` | 15692 | 15s | queue depth, consumer lag, DLQ size |
| `postgres` exporter | `/metrics` | 9187 | 30s | connections, locks, slow queries |
| `redis` exporter | `/metrics` | 9121 | 30s | memory, evictions, hit rate |
| `alloy` | `/metrics` | 12345 | 30s | self-telemetry: queue, dropped records, export failures |
| container stats | — | — | 30s | **per-unit RSS** against `budget.md` §2 |

Intervals are 15s for the request path and the queue (where a spike matters in seconds) and 30s
everywhere else. **Do not lower these.** At 15s × 9 targets the collector is already shipping
continuously inside a 192 MB cap; 5s intervals would triple the series rate for no decision that
is made faster.

`/metrics` is **unauthenticated on the private network and must never be published.** It carries
no personal data (`../allowlist.json`), but it does carry operational detail that need not be
public.

## 3. Retention

Mirrors `packages/db/schema/retention.md` — telemetry is not a long-term store.

| Stream | Retention | Basis |
| --- | --- | --- |
| Logs | **30 days** | legitimate_interests; identifiers only, content never logged |
| Technical traces | **30 days** | same |
| Metrics | **30 days** | aggregates; no subject data |
| **Audit and security log** | **12 months** | legal_obligation — *not* a telemetry stream; it lives in PostgreSQL `audit_log` with a generated `expires_at` |

The split is the point: **telemetry expires in 30 days, the audit log in 12 months, and they are
different stores.** Putting audit events in Loki to keep them for a year would give a 12-month
retention to a store built for 30, with weaker access control than `audit_log`'s `auditor`-only
rule. Never do it.

`retention_days` is also recorded in [`../allowlist.json`](../allowlist.json) so a service and
the server cannot disagree.

### Deletion is not automatic proof

A retention window that has never been observed to delete is a policy, not a control. Verifying
expiry on the external stack is **[NEEDS-HOST]**, exactly as it is for backups
(`../../backup/retention.md` §3).

## 4. Rule files the server loads

```yaml
rule_files:
  - rules/vps.rules.yaml      # free RAM floor, per-unit RSS, disk, backup health, collector health
  - rules/queue.rules.yaml    # queue depth, DLQ growth, back-pressure, consumer lag
  - rules/api.rules.yaml      # error rate, auth-denied and ACL-refusal spikes, availability
```

`rules/cost.rules.yaml` (provider spend vs tenant budget) is a **P1** item and is deliberately
not written: no provider adapter exists to emit `docagent_provider_cost_micros_total`, and a rule
over a metric nobody emits is a rule that never fires.

**No API latency alert exists**, and that is on purpose. `../../capacity/thresholds.md` §7 records
that no latency target is set anywhere in this repository (`API_P95_READ_MS` and friends are
`TODO(measure)`). A latency alert without a measured target either never fires or fires
constantly. It is added when `scripts/load-test.sh` has run on the target VPS — **[NEEDS-HOST]**.

## 5. Cardinality budget

Series are the external stack's cost and the collector's memory. From
[`../allowlist.json`](../allowlist.json):

- metric labels are **bounded** only; `user_ref`, `job_id`, `run_id` and `correlation_id` are
  never labels;
- `tenant_id` appears on **four** metrics only, each with at most one other bounded label;
- `http.route` is a **route template**, never a resolved path — a resolved path makes one series
  per document.

Estimated steady state: **under 5000 active series** for the nine targets. If a change pushes it
past that, the change is wrong, not the budget.

## 6. Not verified

- No target exposes `/metrics`; nothing has been scraped. **[NEEDS-HOST]**
- No Prometheus server exists, on or off VPS. Rules are written but never loaded or unit-tested.
- The 5000-series estimate is arithmetic, not measurement.
- Retention expiry has never been observed.

## 7. Related

- [`rules/vps.rules.yaml`](rules/vps.rules.yaml) · [`rules/queue.rules.yaml`](rules/queue.rules.yaml) · [`rules/api.rules.yaml`](rules/api.rules.yaml)
- [`../allowlist.json`](../allowlist.json) · [`../alloy/redaction.md`](../alloy/redaction.md)
- [`../offvps-checklist.md`](../offvps-checklist.md) — the gate before anything leaves the VPS
- [`../../capacity/budget.md`](../../capacity/budget.md) §2 · [`../../capacity/thresholds.md`](../../capacity/thresholds.md) §7
- [`../../../docs/runbooks/14-move-qdrant-or-observability.md`](../../../docs/runbooks/14-move-qdrant-or-observability.md)

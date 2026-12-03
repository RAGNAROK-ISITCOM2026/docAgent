# infra/observability/alloy/redaction.md — what is dropped, where, and in what order

> Status: **the collector stages exist and are reviewed; they have never processed a real
> record.** `config.alloy:31-75` implements everything below. This file explains the order and
> the gaps, so an operator can tell what the pipeline does and does not protect against.
>
> Field names come from [`../allowlist.json`](../allowlist.json); the reasoning is in
> [`allowlist.md`](allowlist.md).

## 1. Drop before export, not after ingest

```
service stdout / OTLP
        │
        ▼
otelcol.receiver.otlp             ← receives metrics, logs, traces
        │
        ▼
otelcol.processor.transform.strip  ← keep_keys per signal; log body DELETED
        │
        ▼
otelcol.processor.attributes       ← allowlist pass
        │
        ▼
otelcol.processor.batch            ← 256/512, 5 s
        │
        ▼
exporters → Loki / Prometheus / OTLP
```

**Nothing reaches an exporter before the strip stage.** All three receiver outputs route into
`transform.strip`, so there is no signal path that bypasses it. That property is the whole
design: a leak requires a *new pipeline*, not merely a new field.

## 2. The three drop rules

| Signal | Rule | Where |
| --- | --- | --- |
| Traces/spans | `keep_keys(attributes, [...19 keys])` | `config.alloy:50` |
| Logs | `keep_keys(attributes, [...16 keys])` + **body deleted** | `config.alloy:59-61` |
| Metrics | `keep_keys(attributes, [...9 keys])` | `config.alloy:69` |

`keep_keys` is a **whitelist intersection**: anything not named is removed. There is no regex, no
pattern matching, no "redact if it looks like an email". Pattern-based redaction fails on the
format nobody anticipated — an IBAN with spaces, a name in Arabic script, a base64 blob. Dropping
by key name cannot miss a format, because it never inspects the value.

### The log body is deleted outright

Not truncated, not scrubbed, not sampled. `config.alloy:60-61` states the reason: *"Body is
dropped outright: structured fields carry everything we are allowed to keep, and a free-text body
is where content leaks in practice."*

A library that logs `logger.info(f"processing {filename}")` therefore leaks **nothing** past the
collector. This is the single highest-value rule in the file, because it is the one that survives
a careless dependency.

### Metrics get the smallest set

Nine keys, and no `user_ref`, `job_id`, `run_id` or `correlation_id`. Those are unbounded: as a
metric label each would create one time series per request, which is both a 192 MB collector
outage and a per-person behavioural record. See `allowlist.md` §4.

## 3. Order matters, and this is the order

1. **Strip first, allowlist second.** Stripping at the earliest processor means a misconfigured
   later stage cannot re-admit a dropped field — it is already gone from the record.
2. **Batch last.** Batching before stripping would hold un-stripped records in memory, so a
   crash dump or a debug endpoint could expose them. Batches are only ever formed from already-
   clean records.
3. **Export last, over TLS, verified.** `insecure_skip_verify = false` in every exporter. Never
   set it true: an untrusted endpoint is a refused export, not a warning.

## 4. What this pipeline does NOT protect against

Stated plainly, because a reader who believes the collector is sufficient will log something it
cannot save them from.

| Gap | Why the collector cannot help | Where it must be handled |
| --- | --- | --- |
| Content inside an **allowlisted** field | `keep_keys` inspects names, not values. Putting an excerpt in `event` ships the excerpt. | Emission point: `event` is an enumerated code (`allowlist.md` §3) |
| A **real user id** placed in `user_ref` | The collector cannot tell a pseudonym from an id | Pseudonymize **at the emission point** — open item, `../README.md` §4 |
| Content in a **metric name** (not a label) | Metric names are not attributes | Naming review; metric names are bounded by code |
| Content sent to a file or a **third-party SDK** that bypasses OTLP | Never enters this pipeline | Egress allowlist, `../../docker/egress-allowlist.md` |
| A secret on **stdout before Alloy starts** | Ordering | Images log nothing at start-up but a version line |
| `tenant_id` fan-out on metrics | `keep_keys` permits it on all metrics today | Narrow `config.alloy:69` to the four exception metrics (`allowlist.md` §4) |

**The emission point is the real control; the collector is the backstop.** Both exist because
either alone has a failure mode: emission-side discipline fails on a careless dependency, and
collector-side dropping fails on content smuggled inside a permitted field.

## 5. Pseudonymization is upstream, deliberately

`user_ref` arrives already pseudonymized. `config.alloy:29-30` says it: *"`user_ref` is already
pseudonymized at the emission point, never here."*

Doing it in the collector would mean the real identifier travels from the service to the
collector first — across a process boundary, into a buffer, possibly into a crash dump. The
mapping lives in PostgreSQL, not in the telemetry store, and is removed on erasure.

This is **not implemented**: no service emits, so nothing pseudonymizes. Open item in
`../README.md` §4.

## 6. No redaction toggle

There is no environment variable that turns redaction off, down, or into warn-only. The project
rule is that the prohibition is not disableable in production, and a toggle is a disablement
waiting for an incident to justify it.

`scripts/log-leak-test.sh:499-505` encodes the same stance: *"Redaction is not a toggle. A target
that disables it fails the gate rather than skipping it."* A target whose
`PRIVACY_LOG_REDACTION` cannot be confirmed is recorded `skip` — never `pass`.

## 7. Collector memory — why batches are small

Alloy's budget is **192 MB** with an 80 MB tmpfs (`../../capacity/budget.md` §2), and
`oom_score_adj = 800` makes it **the first process the kernel kills**. That is correct: losing
telemetry is survivable, losing the API is not.

`send_batch_size = 256`, `send_batch_max_size = 512`, `timeout = 5s`, remote-write
`max_shards = 1`, `capacity = 500`. The collector must never be the component that breaches the
**1024 MB free-RAM floor**.

## 8. Not verified

- No record has passed through these stages. The drop rules are reviewed, not exercised.
- No allowlist-drop test exists on the collector config (DoD item, `../README.md` §6).
- `tenant_id` metric narrowing (§4) is outstanding.
- Pseudonymization at emission (§5) is outstanding.

## 9. Related

- [`allowlist.md`](allowlist.md) · [`../allowlist.json`](../allowlist.json) · [`config.alloy`](config.alloy)
- [`../prometheus/scrape.md`](../prometheus/scrape.md) — retention and what is scraped
- [`../tests/log_leak_test.md`](../tests/log_leak_test.md) — the proof
- [`../../docker/egress-allowlist.md`](../../docker/egress-allowlist.md) — the path that bypasses OTLP
- [`../../../docs/runbooks/09-log-leak-incident.md`](../../../docs/runbooks/09-log-leak-incident.md)

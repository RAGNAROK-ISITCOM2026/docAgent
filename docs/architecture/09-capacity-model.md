# 09 — Capacity model

> Spec sections: 11
> Status: **proposed policy only. CAPACITY IS UNMEASURED.** Every "measured" column below is
> deliberately blank. A number here is a budget to test, never evidence.
> Phase: P0 policy; P1 fills the measured columns

## Envelope

One VPS: **8 GB RAM, 4 vCPU, 0 GPU**. Keep **≥ 1 GB system RAM free** at all times. CPU priority
goes to the API — a slow upload is a nuisance, a timing-out API is an outage. No generative LLM
weights run on this host.

## Why every measured column is empty

There is no measurement to record:

- `../../infra/capacity/probe-log.md` holds two records. **Both are marked `unmeasured`**, and
  both ran on a 20 vCPU / 15665 MiB development box — **not** the 4 vCPU / 8192 MiB contract
  profile. They cannot be promoted to measurements of the target host.
- The measurement tables in `../../infra/capacity/budget.md` §6 and
  `../../infra/capacity/thresholds.md` §7 are **empty**.
- **No API latency target exists anywhere in the repository.** P50/P95/P99 cannot be assessed
  against a target that has not been written.
- Nothing has been deployed, so no peak RSS, pages-per-minute, error-rate or provider-cost figure
  has ever been observed.

A number becomes "measured" only with a date, a method, and a verifier, on the 4 vCPU / 8192 MiB
profile. None of the three exists yet.

## Proposed RAM budget

| Grouping | Proposed ceiling | Measured peak RSS | Date | Verifier |
|---|---|---|---|---|
| `edge-auth` + `tinyauth` | small, fixed | — | — | — |
| `web` | moderate, steady | — | — | — |
| `api` | largest share of the request path | — | — | — |
| `worker-ocr` | the dominant spike; concurrency 1 | — | — | — |
| `worker-agent` | moderate; bounded parallelism | — | — | — |
| `postgres` | tuned down from defaults | — | — | — |
| `redis` | hard `maxmemory`, eviction on | — | — | — |
| `rabbitmq` | small; carries references only | — | — | — |
| `versitygw` | small | — | — | — |
| System reserve | **≥ 1 GB free** | — | — | — |

Authoritative per-unit limits live in `../../infra/capacity/budget.md` and the compose files. This
table is the architectural intent; do not change a limit in one place only.

## Concurrency and back-pressure

| Control | Initial policy | Measured |
|---|---|---|
| OCR worker concurrency | **1**, with a per-file page and duration cap | — |
| Agent run parallelism | bounded; no unbounded node fan-out | — |
| Queue depth threshold | above it, **apply back-pressure** — reject or defer new jobs rather than accept work the host cannot finish | — |
| Tenant quotas | size, page count, duration | — |
| API CPU priority | above both workers | — |

Back-pressure is a correctness property, not a tuning knob: accepting a job that will exhaust RAM
turns one slow request into a host-wide failure.

## What must be measured, and against what

P50/P95/P99 latency · peak RSS per unit · pages per minute (OCR) · error rate · provider cost per
run. All of it on the **4 vCPU / 8192 MiB** profile, recorded in
`../../infra/capacity/probe-log.md` with a date and a verifier, then promoted into
`budget.md` §6 and `thresholds.md` §7 and reflected here.

**Prerequisite:** write an API latency target first. Measuring against no target produces numbers
nobody can act on.

## Related

- [`04-deployment-units.md`](04-deployment-units.md) — what each grouping contains
- [`05-data-boundaries.md`](05-data-boundaries.md) · [`../../infra/README.md`](../../infra/README.md)
- [`../../evaluation/README.md`](../../evaluation/README.md) — the harness the measurements come from
- [`../runbooks/README.md`](../runbooks/README.md)

# infra/capacity/budget.md — RAM and CPU per unit, and how to recompute it

> Status: **specified**, not measured. Every number below is an *allocation*, not an observation.
> `scripts/vps-capacity-probe` and `scripts/ocr-benchmark` have **not been run**. A number that is
> not measured is not a budget — it is a hypothesis with a limit attached.
>
> Authority: [`../README.md`](../README.md) section 5 is the capacity contract. This file is the
> arithmetic; the compose files are the enforcement.

## 1. The host

Linux VPS, **8 GB RAM / 4 vCPU / 0 GPU**. 8 GB = 8192 MB in this document.
No generative LLM weights run here by default.

**Floor: at least 1024 MB of system RAM stays free.** Free means available to the kernel, page
cache and the operator's SSH session — not "allocated but unused inside a container".

## 2. Steady-state allocation (base stack + Alloy)

| Unit | `mem_limit` | of which tmpfs | `cpus` | `cpu_shares` | `pids_limit` | `oom_score_adj` |
| --- | --- | --- | --- | --- | --- | --- |
| `edge-auth` unit | **192m** | 56m | **0.25** | — | **128** | 0 |
| ├ `edge-auth` (proxy) | 128m | 48m | 0.15 | 1024 | 96 | 0 |
| └ `tinyauth` | 64m | 8m | 0.10 | 1024 | 32 | 0 |
| `web` | 768m | 64m | 0.75 | 1024 | 256 | 0 |
| `api` | 1280m | 128m | 1.5 | **2048** | 512 | 0 |
| `worker-ocr` | 1536m | 512m | 1.0 | 256 | 256 | 600 |
| `worker-agent` unit | **768m** | 96m | **0.75** | — | **256** | — |
| ├ `worker-agent` | 576m | 64m | 0.5 | 512 | 192 | 300 |
| └ `worker-export` | 192m | 32m | 0.25 | 128 | 64 | 500 |
| `postgres` | 1024m | 80m | 0.75 | 1024 | 256 | 0 |
| `redis` | 192m | 16m | 0.25 | 512 | 128 | 0 |
| `rabbitmq` | 384m | 40m | 0.5 | 512 | 256 | 0 |
| `versitygw` | 256m | 32m | 0.5 | 512 | 128 | 0 |
| `alloy` | 192m | 80m | 0.25 | 128 | 128 | 800 |
| **Total** | **6592m** | 1104m | **6.5** | — | — | — |

```
8192m host − 6592m committed = 1600m free   →  floor of 1024m satisfied, 576m of headroom
```

The `edge-auth` row is the capacity-contract allocation for the whole unit; its two containers
(the proxy and `tinyauth`, a pinned upstream image) **subdivide** it rather than adding to it, so
the total is unchanged. Verified against the merged compose output: the two `mem_limit` values sum
to exactly 192 MiB, and the steady-state total to exactly 6592 MiB.

The `worker-agent` row is subdivided the same way. `worker-export` (the same image, started as
`docagent-export-worker`) takes 192m / 0.25 / 64 of it, so the renderer runs without the agent's
LLM key, database grant or egress, and the total is unchanged. It was split out of the row
rather than added to it because the CI runner already spends 512m of the 576m headroom
(`scripts/runner/github-runner@.service`); a 192m addition would have broken the floor whenever a
build ran. Both halves are allocations, not measurements: benchmark `worker-agent`'s peak RSS on a
full LLM run and `worker-export`'s on the largest allowed report before trusting 576m and 192m.
The two `mem_limit` values sum to 768 MiB by arithmetic; re-verify against the merged compose
output on the next render.

Transient, not in the total: `migrations` (one-shot, borrows the `api` row: 1280m / 1.0 — it
completes before `api` starts, so it never coexists with it) and `obs-external-preflight`
(64m / 0.1, one-shot).

### Why `memswap_limit` equals `mem_limit` everywhere

Swap is disabled per container. A swapping store or a swapping API plane turns a memory problem
into a latency problem that looks like a network problem, and it makes P95 unreadable. Hitting
the limit should produce a clean OOM kill with a log line, which the alert rules can act on.

### Why the CPU table oversubscribes 4 vCPU

6.5 requested on 4 available is deliberate: `cpus` is a *ceiling* for a burst, `cpu_shares` is
the *relative weight* under contention. Hard pinning every unit to its share would waste idle
capacity on a mostly-asynchronous workload. Under full contention the weights resolve to roughly
`api` 32% · `edge-auth` 16% · `web` 16% · `postgres` 16% · `worker-agent` 8% · `redis` 8% ·
`rabbitmq` 8% · `versitygw` 8% · `worker-ocr` 4% · `alloy` 2% · `worker-export` 2% (normalized over whoever is
runnable). `api` carries twice any other unit's weight, and `worker-ocr` the lowest of the
application units: **CPU priority to the API** is implemented by that ratio, not by a comment.

### Why `oom_score_adj` is set only upward

Positive values need no privilege and are enough to express the kill order: if the host runs out
of memory, `alloy` dies first, then `worker-ocr`, then `worker-export`, then `worker-agent`. `api`, `web`, `edge-auth`
and the four stores keep the default, so the kernel never chooses the source of truth or the
request path as its victim while a batch worker is available.

### `worker-ocr`'s real heap

1536m `mem_limit` minus 512m of tmpfs leaves **about 1024m of process memory**. tmpfs pages are
charged to the container's memory cgroup, so `/scratch` is spent out of the same 1536m, not out
of the host's free RAM. If the OCR benchmark shows a peak RSS above ~1024m, the fix is to shrink
`/scratch` (fewer pages buffered on disk-image) *or* raise `mem_limit` *and re-derive the whole
table* — never to raise `mem_limit` alone until free RAM drops under the floor.

## 3. Optional profiles break the floor — read before enabling

| Scenario | Committed | Free | Floor of 1024m |
| --- | --- | --- | --- |
| base + `alloy` | 6592m | 1600m | **OK** |
| base + `qdrant` | 7360m | 832m | **VIOLATED** |
| base + `worker-github-docs` | 7360m | 832m | **VIOLATED** |
| base + `qdrant` + `worker-github-docs` | 8128m | 64m | **absurd** |

Neither profile may be enabled by flipping a flag. A re-budget is required first, and the compose
files deliberately do **not** shrink another unit silently.

### Qdrant re-budget — the two honest options

1. **Make room on-VPS.** `worker-ocr` 1536m → 1024m **and** `web` 768m → 640m frees 640m, giving
   `1600 − 768 + 640 = 1472m` free. This is only legitimate if the OCR benchmark shows peak RSS
   comfortably under 1024m − 512m tmpfs = 512m of heap, which is **unlikely** for a page-rendering
   OCR pipeline. Measure before believing it.
2. **Move Qdrant off-VPS** — the expected answer. Per [`../README.md`](../README.md) section 5,
   externalize *before* enabling a second embedding profile, a reranker, or a corpus beyond the
   benchmarked size. Externalizing is gated on the off-VPS privacy checklist: signed DPA,
   documented and validated region, encryption, restricted access, **proven erasure**. Vectors are
   personal data. Fail closed: no checklist, no activation.

`worker-github-docs` (P3) has **no row in the shared capacity table**. It borrows `worker-agent`'s
numbers because it has the same shape — an I/O-bound worker with one HTTPS destination — and this
file does not invent a new allocation for it. Treat it and `worker-agent` as mutually exclusive
until something is measured.

## 4. How to recompute the table after a benchmark

The procedure, so the next person does not re-derive it from taste:

1. **Baseline.** Idle stack, 30 minutes. `scripts/vps-capacity-probe` records per-unit RSS, host
   free RAM, and per-unit CPU seconds. Record *peak*, not average.
2. **Load.** `scripts/ocr-benchmark` on a representative **French / Modern Standard Arabic /
   bilingual** corpus, concurrency 1, with the per-file page cap in force. Record pages per
   minute, duration per page, peak RSS per job, and API P50/P95/P99 **during** the OCR run — the
   second number is the one that proves `api` kept its priority.
3. **Set each limit to `ceil(peak RSS × 1.3)` rounded to 64m.** The 30% is for fragmentation,
   allocator arenas and a GC that has not run yet. Below 1.2 the container OOMs on a normal
   outlier; above 1.5 the limit stops being a limit.
4. **Re-sum.** If the total exceeds `8192 − 1024 = 7168m`, you do not get to raise a limit. You
   either lower a concurrency, lower a cap, or move a component off-VPS.
5. **tmpfs is part of the limit.** Re-check the table in
   [`../compose/volumes.md`](../compose/volumes.md) section 6 in the same pass.
6. **Update three files in one change**: this file, the compose file carrying the number, and
   [`thresholds.md`](./thresholds.md) if a quota or queue threshold moved. A limit that exists in
   only one of the three is a future incident.
7. **Record the evidence** — date, commit, corpus description, the raw probe output path — in the
   table in section 6 below. An unrecorded benchmark did not happen.

## 5. The move-off-VPS trigger, restated numerically

Externalize a component when **any** of these holds for **7 consecutive days at normal load**
(from [`../README.md`](../README.md) section 5):

- host free RAM below 1024m;
- the component's peak RSS above its row in section 2;
- API P95 degraded beyond target *because of* that component;
- its volume's growth projects to fill the disk within 90 days.

Order of externalization, cheapest privacy exposure first: **Grafana/Loki** (keep only the Alloy
collector locally) → **Qdrant** → **VersityGW object storage**. The backup destination is already
off-VPS from day one. Every one of those moves is gated on the same privacy checklist.

## 6. Measurement log — empty

| Date | Commit | What was measured | Corpus | Result | Evidence |
| --- | --- | --- | --- | --- | --- |
| — | — | *nothing yet* | — | — | — |

This stack has never been started. Keep this table empty until it has.

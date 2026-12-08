# infra/capacity/budget.md — RAM and CPU per unit, and how to recompute it

> Status: **specified**, not measured. Every number below is an *allocation*, not an observation.
> The one host-level observation so far (about 4 GB used, 2026-12-08) is in section 3a.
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
| `worker-agent` unit | **1856m** | 96m | **0.75** | — | **256** | — |
| ├ `worker-agent` | 1536m | 64m | 0.5 | 512 | 192 | 300 |
| └ `worker-export` | 320m | 32m | 0.25 | 128 | 64 | 500 |
| `postgres` | 1024m | 80m | 0.75 | 1024 | 256 | 0 |
| `redis` | 192m | 16m | 0.25 | 512 | 128 | 0 |
| `rabbitmq` | 384m | 40m | 0.5 | 512 | 256 | 0 |
| `versitygw` | 256m | 32m | 0.5 | 512 | 128 | 0 |
| `alloy` | 192m | 80m | 0.25 | 128 | 128 | 800 |
| **Total** | **7680m** | 1104m | **6.5** | — | — | — |

```
8192m host − 7680m committed = 512m free    →  floor of 1024m VIOLATED by 512m (since 2026-12-08)
before the worker-export raise (same day): 7552m committed, 640m free, VIOLATED by 384m
before 2026-12-08: 6592m committed, 1600m free, 576m of headroom over the floor
```

`worker-agent` went from 576m to 1536m on 2026-12-08 for the local embedding model; see
section 3a. The paragraphs below describe the split as it was designed at 576m.

The `edge-auth` row is the capacity-contract allocation for the whole unit; its two containers
(the proxy and `tinyauth`, a pinned upstream image) **subdivide** it rather than adding to it, so
the total is unchanged. Verified against the merged compose output: the two `mem_limit` values sum
to exactly 192 MiB, and the steady-state total to exactly 6592 MiB (before the 2026-12-08
worker-agent raise; 7552 MiB by arithmetic since, not re-verified against a render).

The `worker-agent` row is subdivided the same way. `worker-export` (the same image, started as
`docagent-export-worker`) takes 192m / 0.25 / 64 of it, so the renderer runs without the agent's
LLM key, database grant or egress, and the total is unchanged. It was split out of the row
rather than added to it because the CI runner already spends 512m of the 576m headroom
(`scripts/runner/github-runner@.service`); a 192m addition would have broken the floor whenever a
build ran. Both halves are allocations, not measurements: benchmark `worker-agent`'s peak RSS on a
full LLM run and `worker-export`'s on the largest allowed report before trusting 576m and 192m.
The two `mem_limit` values sum to 1728 MiB by arithmetic since 2026-12-08 (768 MiB before);
re-verify against the merged compose output on the next render.

**`worker-export` 192m -> 320m, 2026-12-08 (ADR 0022).** The PDF renderer is now WeasyPrint
(Pango/HarfBuzz, embedded fonts) instead of a hand-written PDF writer. A render at the export body
bound (`ExportLimits.max_body_chars` = 200 000, 58 sections, 406 citations, mixed Latin/Arabic)
peaked at 189 MiB RSS in the `rapport` theme on a **workstation** (section 6); `ceil(189 x 1.3)` is
246, rounded up to 64m is 256m, and 320m leaves room for the `original` theme's source PDF, which
the API caps at 6 MiB. The unit row grows to 1856m and the total to 7680m: this **widens** the floor
violation above by 128m. Accepted for the hackathon demo VPS on the same measured ~4 GB of real use
as section 3a; on a production host it needs one of the section 3a levers first. Not measured on
the VPS.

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

Figures as designed, with `worker-agent` at 576m. Since 2026-12-08 the base alone breaks the
floor; section 3a has the current arithmetic.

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

## 3a. 2026-12-08 demo re-budget — Qdrant and a local embedder on the demo VPS

Decision (maintainer, 2026-12-08): the hackathon demo VPS runs Qdrant at its specified 768m and
`worker-agent` embeds locally with `intfloat/multilingual-e5-small` (fastembed / ONNX Runtime,
CPU, 470 MB fp32, 384 dimensions). This is a demo-box exception to the floor, accepted on one
host-level observation. It is **not** the production design: section 3's options still apply
before real documents.

Committed limits (ceilings, not reservations):

| Set | Committed | Free on paper | Floor of 1024m |
| --- | --- | --- | --- |
| base + `alloy`, `worker-agent` 576m (before) | 6592m | 1600m | OK |
| base + `alloy`, `worker-agent` 1536m | 7552m | 640m | **VIOLATED** by 384m |
| base + `alloy` + `qdrant`, `worker-agent` 1536m (deployed) | 8320m | −128m | **over-committed** |
| the same + CI runner (`MemoryMax=512M`) | 8832m | −640m | **over-committed** |
| deployed set + `worker-export` 192m -> 320m (ADR 0022) | 8448m | −256m | **over-committed** |

Observed: about **4 GB used and 4 GB free** on the VPS with the stack running (maintainer,
2026-12-08). That figure predates this change: `worker-agent` was crash-looping at the time and
Qdrant was not running, so neither the embedder nor Qdrant is in it.

**How 1536m was derived — from a workstation, not the VPS** (section 6, 2026-12-08 rows):

```
embedder process, model loaded + 64 chunks of ~256 tokens, batch 16      ~1025 MiB peak RSS
+ worker clients not in that process (aio-pika, httpx, anthropic,
  qdrant-client): all worker imports 205 MiB − fastembed/onnxruntime 95  ~ 110 MiB
= estimated worker-agent peak                                            ~1135 MiB
ceil(1135 × 1.3) rounded up to 64m (section 4, step 3)                    1536m
```

What that leaves out, so the margin is thinner than 1.3×: the worker's runtime working set during a
run (evidence blocks, HTTP buffers, an LLM response) was not measured, only its imports; the
workstation runs Python 3.14 where the image runs 3.12; and up to 64m of tmpfs is charged to the
same limit (near-empty in practice: export rendering lives in `worker-export`). If the VPS peak is
above ~1180 MiB, the rule gives 1600m; above ~1330 MiB, 1792m.

**Not measured yet on the VPS:** `worker-agent` peak RSS, Qdrant's RSS, and host free RAM with both
running. Measure after the first deploy, during an indexing run:

```sh
# per-container current usage (sample repeatedly while a document is indexed)
docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.CPUPerc}}' \
  | grep -E 'NAME|docagent-'
# peak since container start (cgroup v2, kernel >= 5.19); the container sees its own cgroup
docker exec docagent-worker-agent-1 cat /sys/fs/cgroup/memory.peak
docker exec docagent-qdrant-1 cat /sys/fs/cgroup/memory.peak
# host side: MemAvailable must stay >= 1024 MB, and >= 2048 MB for a build (runner-preflight)
grep MemAvailable /proc/meminfo
```

Then set `worker-agent` to `ceil(peak × 1.3)` rounded to 64m (section 4, step 3) and record the
result in section 6. What fails if this is wrong: the container OOM-kills at 1536m (exit 137,
restart loop, visible in the deploy health gate); the host running short shows up as
`runner-preflight.sh` failing `mem-headroom` before a build or deploy. Kill order under host
pressure is unchanged: `alloy` (800), `worker-ocr` (600), `worker-export` and `qdrant` (500),
`worker-agent` (300). If the measured peak is too high, the cheaper levers are the int8 model
(about 118 MB, but its vectors differ, so it means a new collection) or moving Qdrant off-VPS.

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
| 2026-12-08 | not recorded | host memory with the stack running, before Qdrant and the embedder | none (idle) | about 4 GB used / 4 GB free | maintainer's report; no raw probe output kept |
| 2026-12-08 | working tree | e5-small via fastembed 0.9.1, 1 ONNX thread: load + embed 64 chunks of ~256 tokens (batch 16). **Workstation, not the VPS** | synthetic text | ~1.05 GB peak RSS (`/usr/bin/time -v`); ~6 chunks/s uncapped (the VPS caps the unit at 0.5 CPU: expect less, unmeasured); model ~465 MB on disk | team lead's report; no raw output kept |
| 2026-12-08 | working tree | worker-agent import footprint, `/usr/bin/time -v python -c "import …"`, Python 3.14 venv (image: 3.12). **Workstation** | none | bare 13 MiB; aio-pika+httpx+anthropic 98; qdrant-client 143; fastembed+onnxruntime 95; all together 205 MiB | command output in the session; not kept |
| 2026-12-08 | working tree | `worker-export` WeasyPrint render at the body bound, `/usr/bin/time -v`, Python 3.12 venv, weasyprint 70.0. **Workstation** | synthetic: 58 sections, 196 040 body chars, 406 citations, fr + ar | peak RSS classique 154 MiB, moderne 157, rapport 185 (189 by `time`), original (20-page source) 169; 77-107 pages, 5-6 s each uncapped | command output in the session; not kept |

No probe or benchmark output has been recorded yet; the row above is a spot reading, not a
`scripts/vps-capacity-probe` run.

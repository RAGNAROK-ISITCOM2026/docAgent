# 04 - API memory pressure and the free-RAM floor
Status: untested
Severity: SEV2

> Deployment unit: api (and whichever unit is actually over budget)
> Spec sections: 09, 11
> Phase: P0

**State: written, never executed.** This stack has never been started;
`infra/capacity/budget.md` section 6 (the measurement log) is deliberately empty. Every number
below is an **allocation**, not an observation — a number that is not measured is not a budget.

## Symptoms

- Alert from `vps.rules.yaml`: **free system RAM below 1 GB**, or a unit's RSS above its budget row.
- `api` latency climbs; P95 degrades; WebSocket/AG-UI streams drop and resubscribe.
- A container disappeared and came back: an OOM kill. Swap is disabled per container
  (`memswap_limit == mem_limit`) precisely so this is a **clean kill with a log line** instead of
  a swap-thrashing latency mystery.
- The operator's own SSH session feels slow — the floor exists to protect it.

## Impact

The host is 8 GB / 4 vCPU / 0 GPU. 8192m total. Since 2026-12-08 the demo VPS commits **8320m**
(base 7552m with `worker-agent` at 1536m, plus `qdrant` 768m): over-committed on paper, with no
headroom over the **1024m floor** except what real usage leaves (`infra/capacity/budget.md` §3a).
Before that: 6592m committed, 1600m free, 576m of headroom.

| Unit | `mem_limit` | of which tmpfs | `cpu_shares` | `oom_score_adj` |
| --- | --- | --- | --- | --- |
| `api` | 1280m | 128m | **2048** | 0 |
| `worker-ocr` | 1536m | 512m | 256 | **600** |
| `worker-agent` | 1536m | 64m | 512 | 300 |
| `qdrant` *(profile, deployed)* | 768m | 64m | 256 | 500 |
| `web` | 768m | 64m | 1024 | 0 |
| `postgres` | 1024m | 80m | 1024 | 0 |
| `rabbitmq` | 384m | 40m | 512 | 0 |
| `versitygw` | 256m | 32m | 512 | 0 |
| `redis` | 192m | 16m | 512 | 0 |
| `edge-auth` unit | 192m | 56m | — | 0 |
| `alloy` | 192m | 80m | 128 | **800** |

The kill order is deliberate and is the first thing to understand: under host pressure **`alloy`
dies first, then `worker-ocr`, then `worker-agent`.** `api`, `web`, `edge-auth` and the four
stores keep the default score, so the kernel never picks the source of truth or the request path
while a batch worker is available. If `api` itself was OOM-killed, something is consuming memory
outside the table.

tmpfs counts against the limit: `worker-ocr`'s 512m `/scratch` is spent out of its own 1536m, so
its real heap is about 1024m. A "memory leak" in the OCR worker is often a `/scratch` that is not
being cleaned between files.

## Checks

Read-only and ordered. Resist restarting anything until step 4.

1. **Get the authoritative numbers.** This is the gate that owns the floor.
   ```
   scripts/vps-capacity-probe.sh --json
   ```
   Read these assertions: `ram-floor` (free vs 1024m), `host-profile` (a host that is not 4 vCPU /
   ~8192m makes the sample **incomparable** to the budget table — say so rather than drawing a
   conclusion), `committed-total` (does `budget.md` over-commit this host at all?),
   `unit-within-budget` and `unit-cpu`.
2. **Find out which unit is actually over, and by how much.** The probe reports per-unit observed
   and cgroup **peak** RSS against the budget row. Peak is the number that matters; average hides
   the spike that triggered the kill.
   ```
   docker stats --no-stream --format '{{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}\t{{.PIDs}}'
   ```
3. **Confirm whether an optional profile is enabled.** This is the single most likely cause, and
   it is arithmetic, not diagnosis:

   | Scenario | Committed | Free | 1024m floor |
   | --- | --- | --- | --- |
   | base + `alloy` | 6592m | 1600m | OK |
   | base + `qdrant` | 7360m | 832m | **VIOLATED** |
   | base + `worker-github-docs` | 7360m | 832m | **VIOLATED** |
   | both | 8128m | 64m | absurd |

   ```
   docker compose -p docagent ps --format '{{.Service}}\t{{.State}}'
   ```
   If `qdrant` or `worker-github-docs` is running, the floor was breached by a flag, not by load.
4. **Look for the OOM kill and its victim.**
   ```
   docker compose -p docagent events --since 1h | grep -i oom
   dmesg -T | tail -40
   ```
   No `sudo` without asking; if `dmesg` is restricted, use the container events and the restart
   count from `docker compose ps` instead.
5. **Check whether this is really queue pressure.** A long OCR backlog plus memory pressure is
   usually one cause: [`03-ocr-queue-saturation.md`](03-ocr-queue-saturation.md).
6. **Check the connection pools.** `POSTGRES_MAX_CONNECTIONS` 60, with `api` 20, `worker-agent` 8,
   `worker-ocr` 5 — 33 plus migrations and an operator session. A connection is not free against
   `postgres`'s 1024m. A pool that has been widened by hand is a cause.
7. **Do not chase an API P95 target.** None exists: `API_P95_READ_MS` and `API_P95_WRITE_MS` are
   `TODO(measure)` in `infra/capacity/thresholds.md`. Compare against the last recorded baseline,
   and if there is none, say "no baseline" rather than inventing one.

## Actions

Smallest reversible step first. Shed load before you restart anything.

1. **Shed load.** Confirm back-pressure is engaged on the job queues (threshold 200) so the API
   stops accepting new work while you recover. This costs new submissions, not existing data.
   Expected observation: refusals are typed `429`-class, queue depth stops rising.
2. **Stop an optional profile** if check 3 found one. This is the cleanest 768m you will ever
   recover, and it restores the contract rather than bending it.
   ```
   docker compose -p docagent --profile qdrant stop qdrant
   ```
   Expected observation: free RAM rises by roughly the profile's row; re-run the probe to confirm.
   Qdrant is **never the source of truth** for ACL or versions, so stopping it degrades RAG
   retrieval and nothing else — but note that vectors stay on disk and stay personal data.
3. **Restart the lowest-value unit that is over budget, in kill order.** `alloy`, then
   `worker-ocr`, then `worker-agent`. Each is a bounded loss: `alloy` loses in-flight telemetry,
   `worker-ocr` loses the page in flight (redelivered, capped), `worker-agent` resumes its graph
   from the last checkpoint rather than from zero.
   ```
   docker compose -p docagent up -d --no-deps --force-recreate worker-ocr
   ```
   Expected observation: the unit returns healthy and its RSS starts at baseline.
4. **Restart `api` only if it is itself the unit over budget**, and only after steps 1-3.
   ```
   docker compose -p docagent up -d --no-deps --force-recreate api
   ```
   `--no-deps` keeps Compose from restarting PostgreSQL underneath you. Expected observation:
   in-flight HTTP fails, open WebSocket/AG-UI streams drop and browsers resubscribe, `api` reaches
   healthy inside its `start_period`. Re-run `scripts/smoke-test.sh --json` afterwards.
5. **If `api` RSS climbs back to the same level under the same load, it is a leak, not pressure.**
   Capture the cgroup peak series and escalate. Do not restart on a timer to hide it: a scheduled
   restart papering over a leak is how an incident becomes permanent.
6. **Never raise a `mem_limit` to make an alert stop.** The rule from `infra/capacity/budget.md`
   section 4 is: set each limit to `ceil(peak RSS x 1.3)` rounded to 64m, **re-sum**, and if the
   total exceeds `8192 - 1024 = 7168m` you do not get to raise a limit — you lower a concurrency,
   lower a cap, or move a component off-VPS ([`14-move-qdrant-or-observability.md`](14-move-qdrant-or-observability.md)).
   Changing a limit means updating three files in one change: `budget.md`, the compose file, and
   `thresholds.md` if a quota moved.
7. **Never disable a healthcheck, an alert rule, or swap-off to buy headroom.** Enabling swap turns
   a memory problem into an unreadable latency problem and makes P95 meaningless.

## Rollback

| Action | How to undo |
| --- | --- |
| 1 — load shed | Back-pressure disengages on its own as depth falls below 200. |
| 2 — profile stopped | `docker compose -p docagent --profile qdrant up -d qdrant` — but only after the probe shows the floor is satisfied **with** it running, which per the table it is not. Re-enabling needs a re-budget, not a flag. |
| 3-4 — unit restarts | Nothing to undo; losses were bounded and are described above. |
| 6 — a limit change | Revert all three files together: `budget.md`, the compose file, `thresholds.md`. |

**Point of no return: restarting `postgres` or `versitygw`.** `postgres` is the source of truth and
its graceful stop is 60s for a clean checkpoint — a forced kill risks crash recovery, and the
VersityGW POSIX volume is a **single point of failure**. If pressure is genuinely coming from a
store, that is a platform-owner decision and may end at
[`02-restore-from-backup.md`](02-restore-from-backup.md), not an on-call restart.

Secondary: once you have changed a limit and redeployed, the old arithmetic no longer describes the
host. Record the change before you apply it, not after.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| Floor still breached after steps 1-4 | platform owner, SEV2 | probe JSON before/after, per-unit peaks, which profiles are on |
| `api` or `postgres` OOM-killed | platform owner, SEV1 — the kill order says this should not happen | the event, the cgroup peak, the load at the time |
| RSS climbs back after restart (leak) | platform owner, SEV2 | peak RSS series, request rate, `correlation_id` of the heaviest runs |
| Pressure traced to a store | platform owner, SEV1 | do **not** restart it on call; [`02-restore-from-backup.md`](02-restore-from-backup.md) if data is at risk |
| A unit over budget for 7 consecutive days at normal load | platform owner | the move-off-VPS trigger has fired: [`14-move-qdrant-or-observability.md`](14-move-qdrant-or-observability.md) |
| Floor breached immediately after a deploy | operator on call | [`01-deploy-and-rollback.md`](01-deploy-and-rollback.md) *Rollback* |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- `scripts/vps-capacity-probe.sh --json` at onset, after each action, and at recovery. Append the
  record to `infra/capacity/probe-log.md` — an unrecorded measurement did not happen.
- **Peak** RSS per unit (cgroup peak, not average) and the free-RAM series across the incident.
- Which profiles were enabled, and by whom.
- The OOM event: victim unit, timestamp, restart count.
- API request rate and P50/P95/P99 during the window, with the explicit note that **no latency
  target exists yet** — this incident is a candidate baseline for `API_P95_READ_MS`.
- Any limit, quota or concurrency change: the three files touched, old and new values, the author.

Retention: 12 months with the incident record; the capacity measurements stay permanently in
`infra/capacity/` and feed `../architecture/09-capacity-model.md` when it is written.
**Identifiers and numbers only** — no request bodies, no query strings, no filenames, no emails.

# 03 - OCR queue saturation
Status: untested
Severity: SEV2

> Deployment unit: worker-ocr, rabbitmq, api
> Spec sections: 09, 11
> Phase: P0

**State: written, never executed.** No stack has been started, no OCR job has run, and
`infra/capacity/thresholds.md` section 7 records no calibration. The numbers below are the
**initial settings in force**, not measurements.

Read this first: **back-pressure is the system working, not the system failing.** Above the
threshold `api` refuses a new job with a typed `429`-class error naming the queue and a retry
hint. It never silently grows the queue, never drops a message, and never accepts a job it will
lose later. "We did not take this job" is recoverable; "we took it and lost it" is not. Your task
is to confirm the refusal is correct and to drain the backlog — not to switch the refusal off.

## Symptoms

- Alert `queue.rules.yaml`: queue depth above the back-pressure threshold, consumer lag growing,
  or back-pressure active.
- Uploads are refused with the typed back-pressure error; users report "the platform won't take
  my document".
- OCR progress stalls on the WebSocket/AG-UI stream while the queue keeps growing.
- DLQ growth at the same time — then this is also [`05-rabbitmq-dlq-triage.md`](05-rabbitmq-dlq-triage.md).

## Impact

| Setting | Variable | In force |
| --- | --- | --- |
| Depth that triggers refusal | `QUEUE_BACKPRESSURE_THRESHOLD` | **200** messages per job queue |
| Hard queue length | `RABBITMQ_MAX_QUEUE_LENGTH` | 1000 messages |
| Message TTL before dead-lettering | `RABBITMQ_MESSAGE_TTL_MS` | 86400000 (24 h) |
| OCR concurrency | `OCR_CONCURRENCY` | **1** — not negotiable at P0 |
| OCR prefetch | `RABBITMQ_PREFETCH` | 1 |
| Max pages per file | `OCR_MAX_PAGES_PER_FILE` | 500 |
| Max OCR duration per file | `OCR_MAX_DURATION_SECONDS` | 1800 |

At concurrency 1, **200 queued documents is already hours of backlog.** Nothing is lost: queued
jobs are durable, and the four job queues are `docagent.ocr`, `docagent.agent`, `docagent.export`
and `docagent.privacy`. What degrades is latency and the ability to accept new work. Between 200
and 1000 the platform refuses new jobs but keeps draining; above 1000 RabbitMQ itself rejects and
messages dead-letter instead of consuming the broker's 384m.

`docagent.privacy` saturating is more serious than `docagent.ocr`: it carries erasure and
retention work against a one-month legal deadline. Drain that queue first.

## Checks

Read-only and ordered.

1. **Confirm the depth and which queue.** Messages carry **references only** — `tenant_id`,
   `document_id`, `version_id`, `object_ref`, `job_id`, `run_id`, `correlation_id`. Read depths,
   not payloads.
   ```
   docker compose -p docagent exec rabbitmq rabbitmqctl list_queues \
     name messages messages_ready messages_unacknowledged consumers
   ```
2. **Confirm `worker-ocr` is alive and consuming.** A zero-consumer queue is a dead worker, not a
   capacity problem, and the fix is completely different.
   ```
   docker compose -p docagent ps worker-ocr
   docker compose -p docagent logs --since 15m worker-ocr | tail -50
   ```
   Look for the heartbeat: `WORKER_HEARTBEAT_MAX_AGE_SECONDS` defaults to 120 while
   `OCR_MAX_DURATION_SECONDS` is 1800, which is only safe because the worker loop touches the
   heartbeat **per page**. A worker killed mid-file repeatedly points at that, not at backlog.
3. **Confirm the host is inside its contract.** A saturated queue plus a breached RAM floor is
   [`04-api-memory-pressure.md`](04-api-memory-pressure.md) first.
   ```
   scripts/vps-capacity-probe.sh --json
   ```
   `worker-ocr` is budgeted 1536m with 512m of tmpfs — about **1024m of process heap**. tmpfs
   pages are charged to the same cgroup, so a large `/scratch` is spent out of the worker's own
   limit, not out of host RAM.
4. **Confirm the configured threshold matches reality in one place.** The name lives in
   `infra/env/`, the number in `infra/capacity/thresholds.md`. Two values is the bug.
   ```
   scripts/queue-backpressure-probe.sh --help
   ```
   **Do not run this probe against production.** It submits synthetic jobs, requires `--yes` plus
   a named `--target`, and **refuses `--target production`** outright. On a non-production target
   it reports `threshold-agreement`, `preflight-queue-empty`, `backpressure-refusal`,
   `refusal-is-typed`, `refusal-not-enqueued`, `queue-under-hard-limit` and `probe-cleanup`. Use
   it to prove the mechanism, never to diagnose a live backlog.
5. **Identify the shape of the backlog on identifiers.** One tenant bulk-uploading, or many
   tenants at once? Query `jobs` by `tenant_id` and state and count rows. Count — do not list
   filenames; filenames are personal data here.
6. **Check whether a quota should have caught it.** `TENANT_MAX_UPLOAD_BYTES` 52428800,
   `TENANT_MAX_PAGES_PER_DOCUMENT` 500, `TENANT_MAX_JOB_DURATION_SECONDS` 1800. A single tenant
   past 200 queued documents without hitting a quota means the quota is too loose, which is an
   ADR, not an incident fix.

## Actions

Smallest reversible step first.

1. **Do nothing for one drain interval, and watch.** If `messages_ready` is falling and consumers
   is 1, the system is already recovering. Record pages-per-minute while you wait — it is the
   number `infra/capacity/thresholds.md` section 7 is missing. Expected observation: depth
   decreasing monotonically.
2. **If consumers is 0, restart only `worker-ocr`.** The in-progress page is lost and RabbitMQ
   redelivers the job; the per-file cap bounds the replay.
   ```
   docker compose -p docagent up -d --no-deps --force-recreate worker-ocr
   ```
   Expected observation: `consumers` returns to 1 and `messages_unacknowledged` becomes non-zero.
3. **Drain `docagent.privacy` ahead of `docagent.ocr`** if both are backed up — the legal deadline
   does not pause for OCR. There is **no priority queue configured**, so "re-prioritise" here means
   confirming the privacy consumer is running and healthy, not reordering messages inside
   RabbitMQ. Do not hand-reorder a durable queue.
4. **Leave back-pressure engaged while draining.** It is what stops the backlog doubling. If a
   tenant must get work through urgently, the honest answer is to wait for the drain or to raise
   their priority at the business level — not to disable the refusal.
5. **Do not raise `OCR_CONCURRENCY`.** Two OCR workers on 4 vCPU take CPU from `api`, and the
   weights (`api` 2048 vs `worker-ocr` 256) exist precisely to prevent that. Concurrency moves
   only after `scripts/ocr-benchmark.sh` has produced pages-per-minute and peak RSS **and** an ADR
   records the decision. The budget table must be re-derived in the same change.
6. **If a single tenant caused it, tighten that tenant's quota** rather than touching the global
   threshold. Record the change in `infra/capacity/thresholds.md` section 7 with the evidence.
7. **If depth is approaching 1000**, expect dead-lettering. That is designed behaviour protecting
   the broker's 384m. Move to [`05-rabbitmq-dlq-triage.md`](05-rabbitmq-dlq-triage.md) and do not
   raise `RABBITMQ_MAX_QUEUE_LENGTH` to postpone it.

## Rollback

| Action | How to undo |
| --- | --- |
| 2 — worker restart | Nothing to undo; the job was redelivered. |
| 3 — draining order | Nothing persisted. |
| 6 — tenant quota tightened | Restore the previous value and record both changes. |
| Any threshold edit | Revert the number in `infra/capacity/thresholds.md` **and** the env file in the same change. A threshold that exists in one of the two places is a future incident. |

**Point of no return: purging a queue.** `rabbitmqctl purge_queue` destroys the job references
permanently. The documents themselves survive in PostgreSQL and object storage in their pre-OCR
state, but every queued job must be resubmitted by its owner, and you cannot tell them which ones
without reading identifiers you no longer have. Capture
`list_queues` output and the affected `job_id` set **before** any purge, and treat a purge as a
decision for the platform owner, not for the operator on call.

A second irreversible step: **deleting a message from the DLQ** — see [`05`](05-rabbitmq-dlq-triage.md).

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| Depth still rising after a healthy worker restart | operator on call → platform owner, SEV2 | queue name, depth series, consumer count, `vps-capacity-probe.sh --json` |
| `docagent.privacy` backlog threatens the one-month deadline | DPO, SEV2 | request ids, queue depth, [`10-erasure-job-stuck.md`](10-erasure-job-stuck.md) |
| Depth at `RABBITMQ_MAX_QUEUE_LENGTH`, messages dead-lettering | platform owner, SEV2 | [`05-rabbitmq-dlq-triage.md`](05-rabbitmq-dlq-triage.md) |
| RAM floor breached while draining | operator on call, SEV2 | [`04-api-memory-pressure.md`](04-api-memory-pressure.md) |
| A proposal to raise concurrency or the threshold | platform owner — needs a measurement and an ADR | benchmark output, not an opinion |
| A queue message found to contain document content | security + DPO, **SEV1** | RabbitMQ must carry references only: [`09-log-leak-incident.md`](09-log-leak-incident.md) |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- Queue depth over time per queue (the metric window, not a screenshot of payloads).
- Consumer count, `messages_unacknowledged`, retry counts, DLQ size at onset and at recovery.
- **Pages per minute and duration per page observed during the drain** — this is the measurement
  `infra/capacity/thresholds.md` and `infra/capacity/budget.md` are both waiting for. Append it to
  `infra/capacity/probe-log.md`.
- `scripts/vps-capacity-probe.sh --json` at onset and after recovery.
- The affected `tenant_id` set and the count of refused submissions — counts, not filenames.
- Any quota or threshold change, with the file, the old value, the new value and the author.

Retention: 12 months with the incident record; the capacity measurement is kept permanently in
`infra/capacity/`. **Identifiers and counts only** — a queue payload belongs in no ticket, and a
filename is personal data.

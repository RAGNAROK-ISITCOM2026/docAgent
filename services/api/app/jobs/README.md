# jobs — job and run creation, idempotency, queue publishing

> Deployment unit: api
> Spec sections: 02A, 07, 12
> Phase: P0

## 1. Responsibility

The handoff point between a synchronous request and durable asynchronous work. A client asks for
something long; this module records it, makes it replay-safe, and publishes a **reference** to
RabbitMQ. It never does the work.

**Owns**
- Job and run records: creation, status transitions, correlation identifiers.
- Idempotency keys, so a retried request does not create a second job.
- The RabbitMQ publisher and routing per job type.
- Back-pressure: refusing new work above the queue threshold.

**Does not own**
- Execution — `../../../worker-ocr/`, `../../../worker-agent/`.
- Authorization — `../policy/`.
- The live event stream — `../realtime/`.

## 2. Planned structure

```
jobs/
  service.py          # public interface: create_job, create_run, get_status
  models.py           # job and run records, status enum, transitions
  idempotency.py      # key derivation, conflict detection, stored response replay
  publisher.py        # RabbitMQ publish with confirms and bounded retry
  routing.py          # job type -> queue, priority, per-type caps
  backpressure.py     # queue depth check and rejection policy
```

## 3. Interfaces & contracts

**Inbound** — called by `../documents/` (OCR job on upload completion), `../privacy/` (erasure and
export jobs), and the run endpoints in `../../api_v1.py`.

**Outbound** — PostgreSQL for the durable record, RabbitMQ for the command.

**Message contract** — the payload carries `tenant_id`, `job_id`, `run_id`, `correlation_id`, the
job type, and object references. It never carries document content, an excerpt, or personal data.
Schemas live in `packages/contracts/`.

**Response** — `run_id` and status. Progress arrives through `../realtime/`, not by polling here.

## 4. Implementation plan

> **Status (verified 2026-12-03)** — implemented **and tested**: `idempotency.py` (key, hash,
> replay, conflict), `routing.py` (queues, caps, transitions), `service.py` (authorize -> quota ->
> back-pressure -> row -> publish, with the order asserted). The tables live in
> `../../../../db/migrations/versions/0003_jobs_runs.py`.
>
> Corrections to the previous status block: `router.py` and `schemas.py` are imported by **no
> test**, and the idempotency mechanism is wired into **only one** of the three creating POSTs.
> `POST /jobs` replays correctly; `POST /exports` (`router.py:142`) and
> `POST /privacy/rights-requests` (`../privacy/router.py:31`) *require* the `Idempotency-Key`
> header through `IdempotencyKeyDep` but never call `replay_or_reserve`/`remember` — so a retry on
> either still creates a second job. `POST /documents` requires no key at all.
>
> Not implemented at all: a real publisher (only the `Publisher` Protocol exists — no publisher
> confirms, no bounded retry), the DLQ path, and `models.py`.

### P0
- [x] Job and run tables with explicit status transitions and a terminal-state guard
- [x] Idempotency key per `(tenant_id, operation, client_key)`, replaying the stored response
- [ ] Publisher with publisher confirms, bounded retry, and a dead-letter path
- [x] Routing table with per-type concurrency caps (OCR = 1 to start)
- [x] Back-pressure threshold with a clear rejection status, not a silent queue
- [ ] Integration test: publish, consume, ack, retry, dead-letter

### P1
- [ ] Per-tenant quota and budget checks before publishing
- [ ] Run cancellation propagated to the worker

### P2
- [ ] Indexing jobs for RAG, with the same reference-only rule

## 5. Rules & constraints

- Messages carry references, never content. This is a privacy boundary, not a size optimization.
- PostgreSQL is the durable record; Redis may cache progress but is never the history.
- A job is created only after `../policy/` has authorized the operation.
- Retries are bounded; the DLQ expires after 7 days.
- A worker refuses a message whose document has since been erased.

## 6. Definition of Done

- [ ] Message contract documented and versioned in `packages/contracts/`
- [ ] Unit, integration, security and edge-case tests
- [ ] Logs carry `correlation_id`/`run_id` and no personal data
- [ ] Time, memory, retry and budget limits defined
- [ ] Metrics: queue depth, publish failures, retry and dead-letter rate
- [ ] Operator documentation and rollback procedure
- [ ] DLQ and queue retention listed in the retention tables
- [ ] Inter-tenant and log-leak tests pass

## 7. Related

- [`../README.md`](../README.md) — module layout
- [`../realtime/README.md`](../realtime/README.md) — progress events
- [`../../../worker-agent/README.md`](../../../worker-agent/README.md) — run lifecycle
- [`../../../../db/README.md`](../../../../db/README.md) — RabbitMQ and DLQ rules
- Spec sections 07 (graph execution), 09 (store responsibilities), 12 (contracts)

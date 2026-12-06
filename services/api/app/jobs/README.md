# jobs — job and run creation, idempotency, queue publishing

> Deployment unit: api
> Spec sections: 02A, 07, 12
> Phase: P0

## 1. Responsibility

The handoff point between a synchronous request and durable asynchronous work. A client asks for
something long; this module records it, makes it replay-safe, and publishes a **reference** to
RabbitMQ. It never does the work.

It also serves the **run-scoped reads of what the workers produced** and the **human decisions
recorded against a report**. Those live here rather than in a module of their own because they are
run state and need the run's ACL and nothing else — the same reason `../../api_v1.py` declares the
run and report reads itself.

**Owns**
- Job and run records: creation, status transitions, correlation identifiers.
- Idempotency keys, so a retried request does not create a second job.
- The RabbitMQ publisher and routing per job type.
- Back-pressure: refusing new work above the queue threshold.
- `GET /runs/{run_id}/findings` and `GET /runs/{run_id}/analysis`: the Auditor's findings with
  their evidence, and the Analyzer's claims with their three-way support marker.
- The report patch surface: per-block accept/reject, version restore, and the version history.
  This is where a human decision enters the record, and `patches.py` documents the four
  properties that makes necessary.

**Does not own**
- Execution — `../../../worker-ocr/`, `../../../worker-agent/`.
- Authorization — `../policy/`.
- The live event stream — `../realtime/`.
- The run's **review verdict** — `../../api_v1.py: review_run`. A block decision is not a run
  review, and accepting every block does not discharge one.

## 2. Planned structure

```
jobs/
  service.py          # public interface: create_job, create_run, get_status
  models.py           # job and run records, status enum, transitions
  idempotency.py      # key derivation, conflict detection, stored response replay
  publisher.py        # RabbitMQ publish with confirms and bounded retry
  messages.py              # the contract-shaped message per queue; references only
  exports.py               # GET /exports/{id} and /manifest: the download side,
                           #   re-authorised against the artefact's own sources
  routing.py          # job type -> queue, priority, per-type caps
  backpressure.py     # queue depth check and rejection policy
  findings.py              # GET /runs/{id}/findings, /analysis, GET /documents/{id}/runs:
                           #   worker output, ACL-checked before the read and re-checked on it
  patches.py               # POST /reports/{id}/patch and /restore + the version history:
                           #   per-block accept/reject, append-only, attributable
```

### The three run-scoped reads

| Route | Permission | Serves | Store |
|---|---|---|---|
| `GET /runs/{run_id}/findings` | `FINDING_READ` + run ACL | `FindingPage` — findings with evidence, severity, derived counts | `finding_repository` |
| `GET /runs/{run_id}/analysis` | `ANALYSIS_READ` + run ACL | `Analysis` — claims with `support`, plus coverage | `analysis_repository` |
| `GET /documents/{document_id}/runs` | `ANALYSIS_READ` + document ACL | `run_id[]` | `run_documents` |

`GET /jobs?document_id=` takes the same document read gate (`findings._assert_document_readable`)
before it reads a job: with `JOB_READ` alone it told any reader or auditor whether a document they
could not read existed, quarantined ones included. Unreadable, quarantined, foreign and missing
documents all answer the same `not_found`.

`FINDING_READ` and `ANALYSIS_READ` are separate from `REPORT_READ` deliberately. The report is the
deliverable and is gated behind a recorded review (`assert_review_satisfied`); findings and the
claim-level analysis are the **input** to that review, so a role that may decide has to read them
before any review exists. Folding them into `REPORT_READ` would have made the gate on the report
also gate the evidence for it, and a required review would have been impossible to discharge.

**`GET /documents/{document_id}/analysis` (added with `new-mod`) synthesises nothing.** It lives in
`documents/router.py`, gates on `ANALYSIS_READ` and the document read path, and returns the stored
analysis of that document's most recent run — the same `run_analyses` row `GET /runs/{id}/analysis`
reads, so there is still one source of truth. `Analysis` carries no
`summary` and no `entities` field for the same reason: the Analyzer produces neither, a summary
would be prose this plane invented, and an entity list would be a second uncited view of the same
claims. Group by `field_key` — that keeps every line traceable to a block.

### The report patch

| Route | Permission | Idempotency-Key | Result |
|---|---|---|---|
| `POST /reports/{run_id}/patch` | `REPORT_PATCH` + run ACL | required | `ReportVersion` at `head + 1` |
| `POST /reports/{run_id}/restore` | `REPORT_PATCH` + run ACL | required | `ReportVersion` at `head + 1`, copied from `target_version` |
| `GET /reports/{run_id}/versions` | `REPORT_READ` + run ACL | — | `ReportHistory`, no bodies |
| `GET /reports/{run_id}/versions/{version}` | `REPORT_READ` + run ACL | — | `ReportVersion` |

Four properties, each obtained from the **shape** of the vocabulary rather than from a check that
could be relaxed later:

1. **A reviewer cannot invent a citation.** No request model has a `body` or a `citations` field —
   the entire reviewer vocabulary is accept, reject and a catalogue key. `agents/editor.py`
   receives claims and never passages, so it cannot invent support either.
2. **A rejected block stays in the record.** A decision never removes a section; only the
   `BlockDecisionState` moves. The artefact omits a rejected section, the record keeps it with its
   reason, its author and its timestamp.
3. **Every decision is attributable.** `decided_by` / `decided_at` are stamped from the
   `RequestContext`, never read from the body.
4. **Versions are append-only.** A restore copies forward; it never rewinds. A `base_version` that
   is not the head is a `409 conflict`, not a merge.

`REPORT_PATCH` is in `FROZEN_DOCUMENT_FORBIDDEN`: art. 18 restricts processing to storage, so
reading an existing finding is allowed while recording a *new* decision about a restricted
document is not.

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
> **Corrections to the previous status block (wave 1).**
>
> **An export can now be fetched.** `POST /exports` queued a render and returned a `Job`;
> nothing could retrieve the result. `exports.py` adds the two GETs, and the whole interest is
> *when* authorization happens: the manifest's `sources` are re-checked at download time through
> the document read path, never inherited from export time, because an artefact in object storage
> is evidence that it was allowed once and nothing more. A single source frozen under art. 18 or
> erased since refuses the whole download. The manifest carries no URL and no token — a manifest
> is a record, not a capability — and anything URL-shaped is stripped on the way out even though
> nothing should be writing it. `artifact_store` is provisional and empty because no sink writes
> an artefact yet, so both routes answer 404 rather than 500; **the first real sink owes a
> retention and erasure row in the same change**, since `ExportManifest.expires_at` exists and
> nothing populates it.
>
> **The message now matches its contract.** `create_job` built one flat dict for every kind —
> identity inlined at the top level — and no queue contract has that shape, so
> `core.broker.guard_payload` would have refused every publish. `messages.py` builds each queue's
> message (`identity` nested, plus that queue's own required references) and the guard validates
> it against the generated model for the routing key. Two consequences for callers: an OCR job
> now requires `document_id`, `version_id` and `object_ref` (an OCR job is about a specific
> version, so a job without one was never shippable), and an agent run carries `plan_ref` rather
> than the plan — the subject question stays in PostgreSQL and is read over
> `GET /internal/v1/runs/{run_id}/command`.
>
> **The publisher is real.** `composition.AmqpPublisher` (aio-pika) replaces `LoggingPublisher`,
> which logged `broker.publish_dropped` and then *discarded the message* — every job row the API
> wrote was orphaned because nothing ever reached a worker. The new one opens its channel with
> `publisher_confirms=True` (without confirms a successful `await` means "handed to a socket",
> which is not durability), publishes `DeliveryMode.PERSISTENT` onto a durable topic exchange, and
> makes three bounded attempts over a short backoff. After that the exception propagates,
> `create_job` flags the row through `mark_publish_failed`, and the request fails — so a job never
> looks queued when it is not. `LoggingPublisher` stays in the tree for the tests, and `wire()`
> never registers it.
>
> **Back-pressure is reachable.** `queue_depth` was the literal `0`, so `admit()` could never
> refuse anything. It is now a *passive* queue declare read per request (passive so the probe
> cannot conjure the queue it measures), and `core.deps.get_queue_depth` turns a probe failure
> into a depth over the threshold: an unobservable broker refuses new work.
>
> **The API provisions broker topology before readiness.** It declares the durable exchanges,
> queues and bindings from `jobs.routing.ROUTES` during startup. This avoids a first-deploy cycle:
> workers wait for the API to become healthy, while the API's passive readiness probe requires the
> OCR queue to exist.
>
> **The quota counts.** Both routes passed `used=0`, so `consume_quota` compared 0 against the
> limit and no per-period quota could trip. `POST /jobs` and `POST /exports` now call
> `../policy.consume_usage_quota`, which reserves atomically against a Redis counter and raises
> `quota_exceeded` with a `Retry-After` itself; the verdict's `used` is then passed to
> `create_job`, so its own `consume_quota` re-checks the authoritative number instead of a zero.
>
> **Idempotency now covers `POST /exports`** (`replay_or_reserve`/`remember` with its own route
> constant), so a retried export returns the first `Job` instead of queueing a second render.
> `POST /documents` accepts the header and uses it when present. **And `derive_key` now includes
> `user_id`**: with only `(tenant_id, route, client_key)`, two different users of one tenant who
> sent the same key collided and the second was served the first user's `Job` — a same-tenant
> cross-user read, reported by the frontend teammate and closed for every client, not just the BFF.
>
> `POST /privacy/rights-requests` (`../privacy/router.py`) is still a gate-without-deduplication;
> that router belongs to the privacy module.
>
> Still not implemented: `models.py`, and the PostgreSQL `JobRepository` — the last
> one is blocked on migrations (`jobs.job_id` and `jobs.correlation_id` are `sa.Uuid()` while the
> API mints ADR-0019 opaque ids, and `jobs.idempotency_key` is `NOT NULL` but is not threaded
> through `create_job`). `router.py` and `schemas.py` are still imported by no test.
>
> **The dead-letter path is now built.** `composition.AmqpPublisher.ensure_topology` declares each
> work queue with `x-dead-letter-exchange` (`docagent.dlx`), `x-dead-letter-routing-key`
> (`<queue><RABBITMQ_DLQ_SUFFIX>`), `x-max-length` (`RABBITMQ_MAX_QUEUE_LENGTH`) and
> `x-message-ttl` (`RABBITMQ_MESSAGE_TTL_MS`), and declares one durable DLQ per route bound to the
> DLX with a 7-day TTL (`RABBITMQ_DLQ_TTL_MS`). The API owns this because it is up before any
> worker: a queue a consumer creates has no DLX, and `nack(requeue=False)` would then discard every
> failed delivery instead of routing it. The three env names were already in `infra/env/api.env`
> and are now read and validated by `core.settings`.

### P0
- [x] Job and run tables with explicit status transitions and a terminal-state guard
- [x] Idempotency key per `(tenant_id, operation, client_key)`, replaying the stored response
- [x] Publisher with publisher confirms, bounded retry, and a dead-letter path *(confirms,
      persistence and a 3-attempt bounded retry are in `composition.AmqpPublisher`; the DLX/DLQ
      topology is declared from `RABBITMQ_MAX_QUEUE_LENGTH` / `RABBITMQ_MESSAGE_TTL_MS` /
      `RABBITMQ_DLQ_SUFFIX` / `RABBITMQ_DLQ_TTL_MS` before readiness, so a worker's
      `nack(requeue=False)` routes to the DLQ instead of discarding. A final API publish failure
      still flags the row and surfaces the error — the broker cannot dead-letter a message it never
      received.)*
- [x] Routing table with per-type concurrency caps (OCR = 1 to start)
- [x] Back-pressure threshold with a clear rejection status, not a silent queue
- [ ] Integration test: publish, consume, ack, retry, dead-letter

### P1
- [x] Per-tenant quota and budget checks before publishing *(`consume_usage_quota` on all four
      job-creating paths, metered before anything is stored or published.)*
- [ ] Run cancellation propagated to the worker

### P2
- [ ] Indexing jobs for RAG, with the same reference-only rule

## 5. Rules & constraints

- Messages carry references, never content. This is a privacy boundary, not a size optimization.
- PostgreSQL is the durable record; Redis may cache progress but is never the history.
- A job is created only after `../policy/` has authorized the operation.
- Retries are bounded; the DLQ expires after 7 days. Publishing is 3 attempts x 5 s, then the row
  is flagged and the request fails. Nothing is swallowed.
- `publish=False` writes the row and stops. It exists for one case — a document the quarantine
  gate has not released — and logs `job.held` with the gate's reason code so a held job is visible
  to an operator instead of looking like a lost publish.
- The idempotency key is `(tenant_id, user_id, route, client_key)`. The subject is not optional:
  without it one tenant's users replay each other's responses.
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

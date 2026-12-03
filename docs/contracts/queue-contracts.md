# Queue contracts — payload keys, references only, retry and DLQ

> Deployment unit: rabbitmq, api, worker-ocr, worker-agent
> Spec sections: 02A, 07, 09
> Phase: P0-P1

**Status: specified.** Queue names, limits and payload shapes are read from
[`../../packages/contracts/queues/`](../../packages/contracts/queues/), `../../infra/env/` and
`../../infra/capacity/thresholds.md`. No message has been published on a deployed stack.

## 1. The rule, and how it is enforced rather than requested

**RabbitMQ carries references, never document content and never personal data.** A DLQ message
holds enough to triage — `tenant_id`, `document_id`, `version_id`, `object_ref`, `job_id`,
`run_id`, `correlation_id` — and nothing to read.

The enforcement is
[`queues/_queue-envelope.json`](../../packages/contracts/queues/_queue-envelope.json). Its
`$defs/noContentFields` is a `not`/`anyOf` guard over 15 field names:

`text` · `content` · `body` · `excerpt` · `passage` · `passages` · `prompt` · `response` ·
`completion` · `question` · `filename` · `file_name` · `email` · `subject_text` · `ocr_text`

Every queue schema composes it through `allOf`, and every queue schema is
`additionalProperties: false`. So a producer cannot add a content field without the schema
rejecting the message, and a review is not the only thing standing between a payload and a leak.
The same guard is composed by `schemas/agui-event.json` and by `schemas/agents/structurer.in.json`
— one definition, three channels, no drift.

`object_ref` is a storage key and explicitly **never a presigned URL**: a URL on the bus is a
credential on the bus.

## 2. The four queues

| Queue | Schema | Required keys | Carried limits |
| --- | --- | --- | --- |
| `docagent.ocr` | [`ocr.jobs.json`](../../packages/contracts/queues/ocr.jobs.json) | `identity`, `document_id`, `version_id`, `object_ref`, `ocr_profile`, `attempt` | `max_pages`, `max_duration_seconds`; `languages` capped at 4; `ocr_profile` ∈ `native-first, force-ocr, native-only` |
| `docagent.agent` | [`agent.runs.json`](../../packages/contracts/queues/agent.runs.json) | `identity`, `plan_ref`, `corpus_id`, `budgets`, `attempt` | `budgets.max_tool_calls`, `max_graph_steps`, `run_timeout_seconds` required; `max_node_retries`, `max_cost_micros` optional; `document_ids` capped at 100 |
| `docagent.export` | [`export.jobs.json`](../../packages/contracts/queues/export.jobs.json) | `identity`, `result_ref`, `format`, `attempt` | `settings.include_citations` (default true), `locale`, `redact_sensitive`; `review_record_id` required when policy imposes review |
| `docagent.privacy` | [`privacy.erasure.json`](../../packages/contracts/queues/privacy.erasure.json) | `identity`, `request_id`, `scope`, `stores`, `attempt` | `stores` is 1..32 entries over a closed 15-value store enum |

**`plan_ref`, not the plan.** `agent.runs.json` carries a reference to the stored execution plan.
The plan itself is never inlined on the bus. Same for `result_ref` on the export queue: an
unreviewed result is not exportable, and the queue carries the pointer, not the result.

**`privacy.erasure.json` has no implied success.** A store absent from `stores` is an *incomplete*
erasure. Each entry needs its own `action`, `state` and `proof_count`, and `proof_count` other
than `0` is a failure. The store enum must enumerate every store in `packages/db/schema/erasure.md`:
`postgres`, `postgres-audit`, `objects-documents`, `objects-quarantine`, `objects-exports`,
`qdrant`, `redis`, `rabbitmq`, `checkpoints`, `worker-temp`, `logs-traces`, `identity`, `backups`,
`provider`, `exported-copies`.

## 3. Identity on every message

Every payload embeds
[`schemas/common/identity.json`](../../packages/contracts/schemas/common/identity.json):
`tenant_id` and `correlation_id` required, exactly one of `user_id` or `service_id` (a `oneOf`
with mutual `not`), plus optional `job_id`, `run_id` and `acl_version`. `user_id` is a
pseudonymous reference and never an email address. `acl_version` is part of every cache key, so a
stale ACL must miss the cache.

## 4. Retry, back-pressure and the DLQ

Names live in `../../infra/env/`, numbers in `../../infra/capacity/thresholds.md`, enforcement in
`api` and `worker-*` — never the same value in two places.

| Concern | Variable | Initial setting |
| --- | --- | --- |
| Back-pressure threshold | `QUEUE_BACKPRESSURE_THRESHOLD` | 200 messages, per job queue |
| Hard queue length | `RABBITMQ_MAX_QUEUE_LENGTH` | 1000 messages |
| Message TTL before dead-lettering | `RABBITMQ_MESSAGE_TTL_MS` | 24 h |
| DLQ suffix | `RABBITMQ_DLQ_SUFFIX` | `.dlq` |
| Consumer prefetch | `RABBITMQ_PREFETCH` | 1 |
| OCR concurrency | `OCR_CONCURRENCY` | 1 |

- **Above the threshold `api` refuses the job** with the typed error `back_pressure_active` and
  does not enqueue it. It never lets the queue grow silently, never drops a message, and never
  accepts a job to fail it later. "We did not take this job" is recoverable; "we took it and lost
  it" is not.
- **Dead-letter queues** are `docagent.ocr.dlq`, `docagent.agent.dlq`, `docagent.export.dlq`,
  `docagent.privacy.dlq`. Reaching `RABBITMQ_MAX_QUEUE_LENGTH` dead-letters by design. A growing
  DLQ is an alert, not a normal state. Triage procedure:
  [`../runbooks/05-rabbitmq-dlq-triage.md`](../runbooks/05-rabbitmq-dlq-triage.md).
- **Retry is per-attempt and typed.** `attempt` is required on all four schemas, minimum 1.
  `worker-ocr` caps attempts at `OCR_MAX_ATTEMPTS` (default 3) and retries only
  `RETRYABLE_ERROR_CODES` = `source_unreadable`, `ocr_page_failed`, `ocr_engine_unavailable`,
  `storage_unavailable` — transient infrastructure, not a verdict about the document. A verdict
  about the document is never retried into a different answer.
- **A contract violation is not retried.** A message carrying a forbidden field is refused, the
  delivery goes to the DLQ, and the value is never read.

## 5. Why two consumers hand-write their model

`../../services/worker-agent/orchestrator/runs.py` and
`../../services/worker-ocr/worker_ocr/jobs.py` both parse their queue message by hand instead of
importing the generated Pydantic model. This is deliberate, it is a privacy requirement, and it is
the one place in the repository where the single-source-of-truth rule is knowingly traded away:

> A pydantic `ValidationError` echoes the rejected input in its message. A generated model that
> refused a message carrying `question` or `ocr_text` would copy the user's question or a document
> excerpt into the very log line that reports the refusal.

So both modules reject the forbidden field names **before** any model sees the payload, and report
**field names only** — never a value. `worker_ocr/jobs.py` raises its own `JobContractError`
`from None` precisely so pydantic's original message, which quotes the rejected input, cannot
propagate. `runs.py` says the same in its docstring and names `worker_ocr/jobs.py` as the same
case.

The price: `FORBIDDEN_FIELDS` in `runs.py` mirrors `noContentFields` by hand, so the guard now
lives in three places and a change must be applied to all three. That cost is accepted in exchange
for a refusal that cannot leak. Any future change to `_queue-envelope.json#/$defs/noContentFields`
must be accompanied by a review note listing all three sites.

## 6. Gap — `rag.index` has no contract

`packages/contracts/queues/` has four schemas. There is **no `rag.index.json`**, no reserved queue
name in `../../infra/`, and no DLQ for it. Indexing work therefore has no durable, schema-checked
message shape, and the rule that vectors are personal data with the same ACL, retention and
erasure as their document has no queue contract to attach to. `privacy.erasure.json` already lists
`qdrant` as a store that must report a verdict, so the erasure side of the vector lifecycle is
contracted while the indexing side is not. This is a P2 item and it is not started.

Two smaller gaps: `export.jobs.json` and `privacy.erasure.json` are published but unconsumed — no
service imports their generated model or mirrors them, so unlike the OCR and agent queues their
reference-only guarantee is currently unexercised by any code path.

## 7. Related

- [`contract-register.md`](contract-register.md) · [`error-model.md`](error-model.md) · [`agent-contracts.md`](agent-contracts.md)
- [`sse-and-agui-events.md`](sse-and-agui-events.md) — the other channel bound by `noContentFields`
- [`../runbooks/05-rabbitmq-dlq-triage.md`](../runbooks/05-rabbitmq-dlq-triage.md) · [`../runbooks/03-ocr-queue-saturation.md`](../runbooks/03-ocr-queue-saturation.md)
- [`../../infra/`](../../infra/) — queue names, bindings, limits
- [`../compliance/`](../compliance/) — retention and erasure of what these messages reference

# 05 - RabbitMQ dead-letter queue triage
Status: untested
Severity: SEV2

> Deployment unit: rabbitmq, api, worker-ocr, worker-agent
> Spec sections: 09, 11
> Phase: P0

**State: written, never executed.** No message has ever been published on this stack. The queue
names, suffixes and limits below are the configured contract, not observed behaviour.

The rule that shapes every step here: **RabbitMQ carries references, never document content and
never personal data.** A DLQ message holds `tenant_id`, `document_id`, `version_id`, `object_ref`,
`job_id`, `run_id`, `correlation_id` — enough to triage without reading anything. If you find
anything else in a message, stop triaging and open
[`09-log-leak-incident.md`](09-log-leak-incident.md).

## Symptoms

- Alert from `queue.rules.yaml`: DLQ growing.
- Jobs reported as "failed" by users while the main queue depth looks healthy.
- A queue named `<queue>.dlq` with a non-zero depth: `docagent.ocr.dlq`, `docagent.agent.dlq`,
  `docagent.export.dlq`, `docagent.privacy.dlq` (`RABBITMQ_DLQ_SUFFIX` = `.dlq`).
- A main queue that hit `RABBITMQ_MAX_QUEUE_LENGTH` (1000) — overflow dead-letters by design, see
  [`03-ocr-queue-saturation.md`](03-ocr-queue-saturation.md).

## Impact

A message reaches the DLQ by one of three routes, and they need different answers:

| Route | Meaning | Usual answer |
| --- | --- | --- |
| Retries exhausted | 3 attempts, exponential backoff 30s base / 10 min cap, jittered | investigate the error, then replay |
| Message TTL expired | `RABBITMQ_MESSAGE_TTL_MS` = 86400000 (24 h) — the job waited a day | the backlog was the problem; replay if the document still exists |
| Queue overflow | main queue at 1000 messages | capacity incident first, DLQ second |

Nothing is lost while a message sits in the DLQ. The documents themselves are in PostgreSQL and
object storage; the DLQ entry is a reference to work that did not complete. `docagent.privacy.dlq`
is the exception in urgency: a dead-lettered erasure or retention step means a legal deadline is
running against an unproven erasure — go to [`10-erasure-job-stuck.md`](10-erasure-job-stuck.md)
in parallel.

## Checks

Read-only and ordered.

1. **Depth per DLQ, nothing else.**
   ```
   docker compose -p docagent exec rabbitmq rabbitmqctl list_queues \
     name messages messages_ready consumers | grep '\.dlq'
   ```
2. **Correlate with the main queues** so you know whether this is overflow or failure.
   ```
   docker compose -p docagent exec rabbitmq rabbitmqctl list_queues \
     name messages consumers
   ```
3. **Find the cause in the worker logs, by `correlation_id`** — not by reading the message.
   ```
   docker compose -p docagent logs --since 2h worker-ocr | grep -F "<correlation_id>"
   docker compose -p docagent logs --since 2h worker-agent | grep -F "<run_id>"
   ```
4. **Read the job state from the source of truth, not from the broker.** PostgreSQL is
   authoritative for job and run state; the DLQ is a redelivery artefact.
   ```
   -- counts and states only
   select state, count(*) from jobs where tenant_id = :tenant_id group by state;
   select state, count(*) from runs where tenant_id = :tenant_id group by state;
   ```
5. **If you must inspect a message, inspect only its reference fields.** The RabbitMQ management
   UI "Get messages" with *Requeue: yes* is the read-only form; `rabbitmqctl` has no safe
   non-destructive get. Two hard constraints:
   - **Requeue must be set, or the get is a consume** — that is a destructive action disguised as
     a check, and it belongs in *Actions*, not here.
   - **Never paste a message body into a ticket or chat.** If the body is only references, the
     identifiers are enough on their own. If the body is *not* only references, pasting it
     duplicates a leak into a system with a longer retention than the queue — that is a second
     incident, and the correct response is [`09`](09-log-leak-incident.md).
6. **Before considering a replay, confirm the document still exists and is not erased.** A worker
   **must refuse** a document that has been deleted, and replaying a reference to erased data is
   resurrection:
   ```
   select count(*) from documents where tenant_id = :tenant_id and document_id = :document_id;
   select count(*) from rights_requests where tenant_id = :tenant_id and state <> 'closed';
   ```
   Count 0 on `documents` means **discard, never replay.**

## Actions

Smallest reversible step first.

1. **Fix the cause before moving a single message.** Replaying into a broken worker just refills
   the DLQ and burns three more retries per message. If the cause is a bad digest, roll back first
   ([`01-deploy-and-rollback.md`](01-deploy-and-rollback.md)); if it is capacity, drain first
   ([`03-ocr-queue-saturation.md`](03-ocr-queue-saturation.md)).
2. **Replay through the API, never by hand-crafting a message.** Re-publishing a job is the API's
   job: it re-checks the tenant filter and the ACL before the work is created, applies the quotas,
   and writes the audit entry. A message injected directly into the broker bypasses all of that
   and is indistinguishable from an attack in the audit log. Expected observation: a new `job_id`
   with the same `document_id`, and the DLQ depth falling by exactly the number replayed.
3. **Replay in small batches and watch the DLQ.** One document first. If it dead-letters again,
   the cause is not fixed — stop. Expected observation: the replayed job reaches a terminal
   success state in `jobs`.
4. **Discard, with a record, when the reference is no longer valid.** Valid reasons: the document
   was deleted or erased; the tenant withdrew the job; the version no longer exists. Record
   `job_id`, `document_id`, `tenant_id`, the reason and the authorising role. Expected
   observation: the message count drops and no new job is created.
5. **If `docagent.privacy.dlq` is non-zero, do not discard anything.** An erasure step that failed
   leaves the subject's request **open with access blocked**, and discarding its message hides an
   unproven erasure. Hand it to the DPO via [`10-erasure-job-stuck.md`](10-erasure-job-stuck.md).
6. **Never raise `RABBITMQ_MESSAGE_TTL_MS` or `RABBITMQ_MAX_QUEUE_LENGTH` to make a DLQ stop
   growing.** The DLQ growing is the alarm, and the limits protect the broker's 384m against a
   `vm_memory_high_watermark` of 0.6. Changing them needs a measurement and
   `infra/capacity/thresholds.md` updated in the same change.

## Rollback

| Action | How to undo |
| --- | --- |
| 2-3 — replay | Cancel the newly created job through the API. The original DLQ message is gone, but the job record and its reference remain in PostgreSQL. |
| 4 — discard | **Not reversible.** Only the recorded reference survives. |
| 6 — a limit change | Revert the env file and `infra/capacity/thresholds.md` together. |

**Point of no return: consuming or purging a DLQ message.** Two forms, both irreversible:

- `rabbitmqctl purge_queue docagent.ocr.dlq` destroys every reference in that DLQ.
- A management-UI "Get messages" **without Requeue** consumes the message you were trying to read.

After either, you cannot tell an owner which jobs to resubmit, because the identifiers are gone.
Capture `list_queues` output and the full `job_id` set **before** any destructive step, and treat
a purge as a platform-owner decision with the affected tenants informed.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| A DLQ message contains document content, a filename, an excerpt or an email | security + DPO, **SEV1** | the contract is broken, not the queue: [`09-log-leak-incident.md`](09-log-leak-incident.md). Report the field name, never the value |
| `docagent.privacy.dlq` non-zero | DPO, SEV2 | request ids, store names, [`10-erasure-job-stuck.md`](10-erasure-job-stuck.md) |
| A replayed message references a document from another tenant | security + DPO, **SEV1** | [`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md) |
| DLQ refills after a fix | platform owner, SEV2 | error codes by `correlation_id`, retry counts, the deployed digest set |
| Overflow dead-lettering at 1000 | platform owner, SEV2 | [`03-ocr-queue-saturation.md`](03-ocr-queue-saturation.md) |
| A proposal to purge | platform owner | the `job_id` set that would be lost, and the tenants to inform |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- DLQ depth per queue at onset, after each batch, and at recovery.
- The `job_id` / `run_id` / `correlation_id` set of every message replayed or discarded, with the
  reason and the authorising role per discard.
- Error codes and retry counts from the worker logs, by `correlation_id`.
- The deployed digest set at the time (a DLQ burst is often a release).
- For any limit change: file, old value, new value, author.

Retention: 12 months with the incident record; discard decisions are kept with the audit entry
they produced. **References and identifiers only** — a message body never enters a ticket, and a
filename is personal data.

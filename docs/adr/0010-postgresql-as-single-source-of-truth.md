# 0010 - PostgreSQL as the single source of truth; RabbitMQ carries references only
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, backend lead, privacy officer, infra-ops
Spec sections: 02A, 05, 08, 08A-F, 08A-G, 09, 11
Phase: P0

## Context

Section 09 assigns PostgreSQL the role of *"Source de vérité"* for tenants, application users,
roles, documents, versions, jobs, runs, approvals, findings, audit and the S3 pointers — and names
what must not go in it: *"PDF/images binaires ni cache éphémère."* Every other store is defined
relative to it. VersityGW holds bytes but not *"États de workflow métier comme seule source"*. Redis
is a cache that may not hold *"Jobs durables, historique officiel"*. Qdrant must never be the
*"Source de vérité sur ACL et versions"*. Section 02A states the rule for the bus plainly:
*"PostgreSQL journalise les états critiques ; Redis accélère les notifications mais n'est pas la
source de vérité."*

The queue rule is stricter than it first looks. Section 09's "do not store here" column for RabbitMQ
reads *"Contenu de document, extrait ou donnée personnelle ; transmettre des références objet"* —
messages carry references, never content. The reason is retention and erasure, not elegance: a queue
is a store, it holds messages for up to 7 days including the DLQ, and a message body containing a
document excerpt would be an uncontrolled copy of personal data in a place with no ACL, no tenant
filter and no erasure hook. Keeping the body to identifiers makes the queue's retention irrelevant to
the document's.

This is the decision that makes erasure provable at all. Section 08A-G requires erasure across every
store, each step idempotent and re-runnable, with the request left **open** and access **blocked** if
any store fails — *"jamais « effacé » sans preuve"*. That is only possible if one store authoritatively
knows which objects, vectors, cache keys, checkpoints and exports belong to a document. PostgreSQL is
that store.

In the repository, the shape is *implemented*: the schema and its tenancy, retention and erasure
documents live in [`../../packages/db/schema/`](../../packages/db/schema/) with row-level tenancy in
[`../../packages/db/migrations/tenancy_rls.py`](../../packages/db/migrations/tenancy_rls.py); the retention table
exists as data in
[`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py), whose
docstring records the constraint that *"a new store must appear here before it may hold real data"*
and that the test suite asserts the erasure checklist covers every store in the table. The queue
contract is in [`../../packages/contracts/queues/`](../../packages/contracts/queues/), and
[`../../services/worker-agent/orchestrator/ports.py`](../../services/worker-agent/orchestrator/ports.py)
describes a queue message body as *"the raw JSON of an `agent.runs` message: references only"*.

## Decision

PostgreSQL is the single source of truth for identity, documents, versions, jobs, runs, approvals,
findings, audit and object pointers; every other store is derived, cacheable or replaceable, and
RabbitMQ messages carry references and identifiers only — never document content, an excerpt, or
personal data.

## Options rejected

- **Event sourcing on RabbitMQ as the authoritative history** — would make the official record live
  in a transport with 7-day expiry and a DLQ, and would make "what is the current state of this run"
  a replay rather than a query. Section 02A puts critical state in PostgreSQL deliberately.
- **Workflow state in the object store** — forbidden by section 09's "do not store here" column for
  VersityGW. Object storage has no transactions, so two concurrent approvals could both appear to
  succeed.
- **Run state in Redis for speed** — forbidden by section 09, and it would make the audit history
  depend on a memory-capped cache ([`0006-redis-is-cache-only.md`](0006-redis-is-cache-only.md)).
- **Document content in the message body to save a fetch** — the tempting optimisation, and the one
  that breaks erasure. It would put personal data in the queue and the DLQ for up to 7 days with no
  ACL and no erasure path, and would also grow messages to OCR size on a memory-capped broker. The
  worker fetches by reference instead, and section 08A-G adds the complementary rule: *"un worker
  refuse tout document supprimé"*.
- **Letting the vector index answer "which version is current"** — refused by section 09. An index
  can be stale, rebuilt or absent; the version and the ACL are facts, and facts live in the database.
- **Two sources of truth, reconciled periodically** — reconciliation is a euphemism for a window in
  which the two disagree. During that window an authorisation or erasure decision would be made from
  the wrong copy.

## Consequences

**Easier.** There is one place to ask who may read what, which version is current, and what must be
erased — which is what lets the ACL predicate in
[`../../services/api/app/policy/acl.py`](../../services/api/app/policy/acl.py) be a single
function called before and after every read. Erasure becomes an enumerable checklist driven from the
retention table, and the audit journal is a real journal rather than an aggregation of logs.

**Harder.** PostgreSQL becomes the component whose availability is the product's availability, and
its loss is unrecoverable without a tested restore — not a backup, a *restore*
([`../runbooks/02-restore-from-backup.md`](../runbooks/02-restore-from-backup.md)). Section 11 also
requires its connection pool to stay small to protect the API's memory, so every unit must be
economical with connections. And because the queue carries only references, every worker needs a
fetch step and must handle the reference having become invalid — a document erased or frozen between
enqueue and execution.

**Must now be watched.**
- Connection pool usage and query latency against the API's P95 budget.
- Backup freshness and restore drill results, with dates:
  [`../../scripts/restore-drill.sh`](../../scripts/restore-drill.sh).
- DLQ depth and message age, bounded at 7 days:
  [`../runbooks/05-rabbitmq-dlq-triage.md`](../runbooks/05-rabbitmq-dlq-triage.md).
- That no message body acquires a content field. This is the regression that would be invisible in
  production and obvious only in a leak test.
- That every new table holding personal data arrives with its retention and erasure rows in the same
  change, which the retention table's own test suite enforces.

## Compliance impact

This decision is what makes the section 08A-F retention table and the section 08A-G erasure procedure
implementable, and it is the reason erasure can be *proved* rather than asserted. PostgreSQL itself
appears in both tables, including the rule that the audit journal is **pseudonymised** rather than
deleted — it is retained for 12 months as security and audit evidence, while the content it refers to
is deleted. RabbitMQ appears with a 7-day expiry and the note that messages are limited to references.
See [`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md),
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md) and
[`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py).

The "references only" rule on the bus is a data-minimisation control with a concrete effect: a
document's erasure does not have to chase copies through queue backlogs, because there are none.

Both stores run on the VPS, so there is **no sub-processor, no transfer and no DPIA screening change**
from this ADR. Encryption at rest applies to both volumes per section 09, with a separate key for
backups, and section 09's fail-closed rule stands above all of it: without verified encryption at
rest, no real documents.

One honest limitation: a backup taken before an erasure still contains the erased document for the
length of the 30-day rolling window. Section 08A-G's answer is procedural, not technical — the
erasure register is kept separately and replayed before any restored copy returns to service.

## Verification

- [`../../packages/db/schema/tenancy.md`](../../packages/db/schema/tenancy.md) and
  [`../../packages/db/migrations/tenancy_rls.py`](../../packages/db/migrations/tenancy_rls.py) — tenant isolation at
  the row level.
- [`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py) — the
  retention table as data, with the test that the erasure checklist covers every store in it.
- [`../../scripts/erasure-e2e-test.sh`](../../scripts/erasure-e2e-test.sh) — no trace of the test
  document in any active store.
- [`../../services/worker-agent/tests/test_log_leak.py`](../../services/worker-agent/tests/test_log_leak.py)
  and [`../../scripts/log-leak-test.sh`](../../scripts/log-leak-test.sh) — a synthetic personal-data
  value must not appear in logs, traces, or anywhere it was not expected.
- [`../../packages/contracts/tests/test_no_content_on_bus_or_stream.py`](../../packages/contracts/tests/test_no_content_on_bus_or_stream.py)
  — the assertion that queue messages and streamed events carry no document content.
- [`../../packages/contracts/queues/`](../../packages/contracts/queues/) — the message schemas that
  make "references only" a contract rather than a habit.
- [`../../scripts/migrate-check.sh`](../../scripts/migrate-check.sh) — migration and rollback checks.

## Related

- [`0002-versitygw-over-minio-aistor.md`](0002-versitygw-over-minio-aistor.md) — the store that holds
  bytes but not truth
- [`0006-redis-is-cache-only.md`](0006-redis-is-cache-only.md) — the cache contract
- [`0005-qdrant-optional.md`](0005-qdrant-optional.md) — the index that is never authoritative
- [`../../db/README.md`](../../db/README.md) — store roles, encryption and migrations (spec 09)
- [`../compliance/README.md`](../compliance/README.md) — retention and erasure (spec 08A-F, 08A-G)

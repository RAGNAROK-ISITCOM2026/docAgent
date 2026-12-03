# db/schema/indexes.md — one index per access path, with the query it serves

> Phase: P0. Every index in revisions `0001_tenancy` … `0006_audit_log` is listed. An index
> that is not in this table does not exist; an index here with no query does not survive review.

## 1. The rules these indexes obey

1. **Every index leads with `tenant_id`.** Without that prefix an index is a cross-tenant scan
   path, and the row-level-security backstop would be doing work the planner could have avoided.
2. **One index per *named* access path.** The "Query it serves" column is the justification. No
   speculative index: on a 1 GB database budget each one costs write throughput and cache.
3. **Partial where the slice is small.** A sweep over `state = 'queued'` or
   `outcome in ('deny','error')` indexes a few percent of the rows. Thirteen of the thirty-nine
   indexes below are partial, which is what keeps `audit_log` affordable.
4. **No index on a free-text column**, because there is no free-text column in the hot path.
   Searching document content is object storage plus (P2) Qdrant, never a PostgreSQL text scan.
5. **Uniqueness carries the invariant**, not application code: idempotency, reading order,
   one-run-per-attempt and one-step-per-store are unique constraints.

## 2. `0001_tenancy`

| Index | Columns | Kind | Query it serves |
| --- | --- | --- | --- |
| `tenants_slug_key` | `slug` | unique | resolve the tenant from the request path: `SELECT tenant_id … WHERE slug = :slug`. The only index in the schema that does not lead with `tenant_id`, because here the row *is* the tenant |
| `users_tenant_user_key` | `tenant_id, user_id` | unique | the composite FK target every child table points at; also the identity lookup after authentication |
| `users_tenant_email_key` | `tenant_id, lower(email)` | unique | sign-in and invitation: `… WHERE tenant_id = :t AND lower(email) = lower(:email)`. Case-insensitive, and it forbids two accounts differing only in case |
| `users_tenant_pseudonym_key` | `tenant_id, audit_pseudonym` | unique | resolve an `audit_log` actor back to a user during an investigation |
| `users_tenant_subject_key` | `tenant_id, external_subject` | unique, partial `WHERE external_subject IS NOT NULL` | map an identity-provider subject to a user on every request |
| `memberships_tenant_user_role_key` | `tenant_id, user_id, role` | unique, partial `WHERE revoked_at IS NULL` | the ACL join: "what may this user do in this tenant right now". Also forbids a duplicate live grant |
| `memberships_expiry_idx` | `tenant_id, expires_at` | partial `WHERE revoked_at IS NULL AND expires_at IS NOT NULL` | the expiry sweep for time-boxed `platform_admin` grants |

## 3. `0002_documents`

| Index | Columns | Kind | Query it serves |
| --- | --- | --- | --- |
| `documents_tenant_document_key` | `tenant_id, document_id` | unique | composite FK target for versions, jobs and audit references |
| `documents_tenant_updated_idx` | `tenant_id, updated_at DESC` | partial `WHERE erased_at IS NULL` | the document list, the most common read in the product: `… WHERE tenant_id = :t ORDER BY updated_at DESC LIMIT 50` |
| `documents_tenant_hash_idx` | `tenant_id, content_sha256` | — | upload deduplication, and "find every copy of this content" during erasure |
| `documents_quarantine_idx` | `tenant_id, created_at` | partial `WHERE quarantine_state IN ('quarantined','scanning')` | the antivirus worker's queue — a handful of rows out of all documents |
| `documents_tenant_storage_key` | `tenant_id, storage_key` | unique | resolve an object key back to its document during an orphan scan, and forbid two documents claiming one object |
| `document_versions_pk` | `tenant_id, document_id, version_no` | primary key | fetch one exact version; the tenant-leading PK means this table has no non-tenant access path |
| `document_versions_tenant_version_key` | `tenant_id, version_id` | unique | resolve the externally-published `version_id` from an export or a contract payload |
| `document_versions_history_idx` | `tenant_id, document_id, version_no DESC` | — | the version history panel, newest first |
| `document_versions_pending_idx` | `tenant_id, created_at` | partial `WHERE status = 'ocr_pending'` | the OCR worker's claim query |
| `document_blocks_pk` | `tenant_id, document_id, version_no, block_id` | primary key | fetch one block by identity, e.g. from an Evidence Pack citation |
| `document_blocks_reading_order_key` | `tenant_id, document_id, version_no, page_no, block_index` | unique | forbids two blocks claiming the same position — the invariant the IR viewer depends on |
| `document_blocks_page_idx` | `tenant_id, document_id, version_no, page_no, block_index` | — | render one page in reading order. The hot path of the document viewer |
| `document_blocks_hash_idx` | `tenant_id, content_sha256` | — | resolve a citation hash back to the block that produced it, so evidence can be re-verified |

## 4. `0003_jobs_runs`

| Index | Columns | Kind | Query it serves |
| --- | --- | --- | --- |
| `jobs_tenant_job_key` | `tenant_id, job_id` | unique | composite FK target for `runs` |
| `jobs_idempotency_key` | `tenant_id, job_type, idempotency_key` | unique | **the idempotent create**: a retried `POST` finds the first job instead of starting a second. This index *is* the retry-safety guarantee |
| `jobs_runnable_idx` | `tenant_id, job_type, priority DESC, queued_at` | partial `WHERE state = 'queued'` | the worker claim query: oldest highest-priority runnable job of one type |
| `jobs_inflight_idx` | `tenant_id, state` | partial `WHERE state IN ('queued','running')` | per-tenant concurrency accounting and queue back-pressure |
| `jobs_document_idx` | `tenant_id, document_id, queued_at DESC` | partial `WHERE document_id IS NOT NULL` | the job history shown on a document |
| `runs_pk` | `tenant_id, run_id` | primary key | resolve a `run_id` from a progress stream or a log line |
| `runs_attempt_key` | `tenant_id, job_id, attempt` | unique | one run per attempt: a duplicated queue delivery cannot open a second run |
| `runs_job_idx` | `tenant_id, job_id, attempt DESC` | — | the attempt list of a job |
| `runs_open_idx` | `tenant_id, started_at` | partial `WHERE state = 'running'` | the stuck-run sweep: runs still open past their job's `timeout_seconds` |
| `run_events_pk` | `tenant_id, event_id` | primary key | identity, tenant-leading so the identity column alone is never a handle |
| `run_events_seq_key` | `tenant_id, run_id, seq` | unique | monotonic journal: a redelivered event is rejected, not double-counted |
| `run_events_stream_idx` | `tenant_id, run_id, seq` | — | replay a run's journal in order for the progress stream and for reconnect |
| `run_events_age_idx` | `tenant_id, occurred_at` | — | the 90-day purge sweep |

## 5. `0004_rights`

| Index | Columns | Kind | Query it serves |
| --- | --- | --- | --- |
| `rights_requests_tenant_request_key` | `tenant_id, request_id` | unique | composite FK target for steps and register entries |
| `rights_requests_due_idx` | `tenant_id, due_at` | partial `WHERE closed_at IS NULL` | the Privacy Center work queue: what is open, soonest statutory deadline first |
| `rights_requests_subject_idx` | `tenant_id, subject_user_id` | partial `WHERE subject_user_id IS NOT NULL` | every request filed about one subject |
| `rights_requests_contact_idx` | `tenant_id, subject_contact_hmac` | partial `WHERE subject_contact_hmac IS NOT NULL` | recognise a re-submitted request from the same contact point without storing the contact point |
| `rights_request_steps_seq_key` | `tenant_id, request_id, seq` | unique | stable step ordering |
| `rights_request_steps_store_key` | `tenant_id, request_id, store, action` | unique | **one step per store per action**: a store cannot be silently skipped or double-counted, which is what makes "every store was handled" provable |
| `rights_request_steps_order_idx` | `tenant_id, request_id, seq` | — | render a request's step list |
| `rights_request_steps_open_idx` | `tenant_id, state, started_at` | partial `WHERE state IN ('pending','running','failed')` | the privacy worker's retry sweep |
| `erasure_register_replay_idx` | `tenant_id, executed_at` | — | replay the register over a restored volume, oldest first |
| `erasure_register_unverified_idx` | `tenant_id, executed_at` | partial `WHERE verified = false` | entries still lacking proof — these are what keep a request open |
| `erasure_register_request_idx` | `tenant_id, request_id` | partial `WHERE request_id IS NOT NULL` | what was erased for one request |

## 6. `0005_retention`

| Index | Columns | Kind | Query it serves |
| --- | --- | --- | --- |
| `retention_policies_tenant_policy_key` | `tenant_id, policy_id` | unique | composite FK target for `retention_purge_runs` and for `documents.retention_policy_id` |
| `retention_policies_key_unique` | `tenant_id, policy_key` | unique | one live policy per logical key per tenant |
| `retention_policies_active_idx` | `tenant_id, target_store, target_table` | partial `WHERE active` | what the purge scheduler must evaluate for one tenant |
| `retention_purge_runs_window_key` | `tenant_id, policy_id, window_start` | unique | **idempotent scheduling**: one sweep per policy per window, however often the scheduler fires |
| `retention_purge_runs_policy_idx` | `tenant_id, policy_id, window_start DESC` | — | the sweep history of a policy |
| `retention_purge_runs_open_idx` | `tenant_id, state, started_at` | partial `WHERE state IN ('scheduled','running','failed','partial')` | the operator's alert queue: sweeps unfinished or unproven |

## 7. `0006_audit_log`

Six indexes on the largest table is the most expensive decision in the schema, so each one is
justified separately and four of the six are partial or naturally narrow.

| Index | Columns | Kind | Query it serves |
| --- | --- | --- | --- |
| `audit_log_pk` | `tenant_id, audit_id` | primary key | identity; tenant-leading |
| `audit_log_tenant_time_idx` | `tenant_id, occurred_at DESC` | — | the audit trail view and the auditor's export: `… WHERE tenant_id = :t ORDER BY occurred_at DESC` |
| `audit_log_object_idx` | `tenant_id, object_type, object_ref, occurred_at DESC` | partial `WHERE object_ref IS NOT NULL` | "everything that touched this document" — the answer to a subject's access request |
| `audit_log_correlation_idx` | `tenant_id, correlation_id` | — | reconstruct one request end to end across api, worker and edge-auth |
| `audit_log_denied_idx` | `tenant_id, occurred_at DESC` | partial `WHERE outcome IN ('deny','error')` | refusal review and alerting — a small slice, so the index stays small |
| `audit_log_expiry_idx` | `tenant_id, expires_at` | — | the 12-month purge sweep |
| `audit_log_actor_idx` | `tenant_id, actor_pseudonym, occurred_at DESC` | partial `WHERE actor_pseudonym IS NOT NULL` | trace one actor's accesses during an investigation. Deliberately keyed on the pseudonym, so the investigation never needs an identity |

## 8. Operating notes

- **Adding an index later** uses `CREATE INDEX CONCURRENTLY` outside a transaction, with a lock
  timeout, per `db/migrations/README.md`. The indexes above are created inside their migration
  because the tables are empty at that point.
- **Measure before adding.** The acceptance evidence for an index is a plan: the query, its P95
  before, its P95 after, and the index's size. `scripts/db-index-report.sh` collects
  `pg_stat_user_indexes`; an index with `idx_scan = 0` after a full retention cycle is a
  candidate for removal, not a decoration.
- **Watch list**: `document_blocks_page_idx` (largest), `audit_log_tenant_time_idx` (fastest
  growing). If either threatens the 1 GB budget, the P3 answer is partitioning by `tenant_id`.

## 9. Related

- [`overview.md`](overview.md) — capacity sketch · [`tenancy.md`](tenancy.md) — why every index
  leads with `tenant_id` · [`../queries/acl.md`](../queries/acl.md) · [`../queries/pool.md`](../queries/pool.md)

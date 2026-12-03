# db/schema/erasure.md — erasure register and verification queries

> Phase: P0 — no real document is accepted before this register is filled and proven.

**State: filled for the P0 schema (revisions `0001_tenancy` … `0006_audit_log`).** Every row was
added by the migration that creates the column, in the same change as its
[`retention.md`](retention.md) row. `scripts/migrate-check.sh` requires the migration's revision
id in **both** files. Every query below is bound with `:tenant_id` plus the subject or document
identifier, returns a **count**, and is the proof recorded in the `erasure_register` table
(`0004_rights`) — which itself refuses to store a verification query that does not begin with
`select count`.

## Why a verification query is mandatory

The project rule is: **never report "erased" without proof.** A row here is not a promise that
erasure happens — it is the query that proves it did. `scripts/erasure-e2e-test.sh` runs these
queries after an erasure request and fails if any returns a row. A store whose verification query
is missing or cannot run is a **failed** erasure, not an unverified one, and the subject's request
stays open with access blocked.

## Register

| Store | Table | Column | Erasure action | Verification query / check | Expected result | Added by (revision) |
| --- | --- | --- | --- | --- | --- | --- |
| PostgreSQL | `users` | `email`, `full_name`, `external_subject`, `last_seen_at` | anonymise in place (the row survives so author references stay non-null): `email` becomes `erased+<user_id>@invalid.local`, the others become NULL, `status` becomes `erased` | `SELECT count(*) FROM users WHERE tenant_id = :tenant_id AND user_id = :user_id AND (full_name IS NOT NULL OR external_subject IS NOT NULL OR last_seen_at IS NOT NULL OR email NOT LIKE 'erased+%@invalid.local')` | 0 | `0001_tenancy` |
| PostgreSQL | `users` | `audit_pseudonym` | kept until the audit horizon, then deleted with the row | `SELECT count(*) FROM users WHERE tenant_id = :tenant_id AND user_id = :user_id AND audit_pseudonym IS NOT NULL AND erased_at < now() - interval '365 days'` | 0 | `0001_tenancy` |
| PostgreSQL | `memberships` | all columns | row delete | `SELECT count(*) FROM memberships WHERE tenant_id = :tenant_id AND (user_id = :user_id OR granted_by_user_id = :user_id)` | 0 | `0001_tenancy` |
| PostgreSQL | `documents` | all columns | row delete (cascades to versions and blocks by composite FK) | `SELECT count(*) FROM documents WHERE tenant_id = :tenant_id AND document_id = :document_id` | 0 | `0002_documents` |
| PostgreSQL | `document_versions` | all columns | row delete by cascade | `SELECT count(*) FROM document_versions WHERE tenant_id = :tenant_id AND document_id = :document_id` | 0 | `0002_documents` |
| PostgreSQL | `document_blocks` | all columns | row delete by cascade | `SELECT count(*) FROM document_blocks WHERE tenant_id = :tenant_id AND document_id = :document_id` | 0 | `0002_documents` |
| PostgreSQL | `documents` | `owner_user_id` | anonymise: reassigned to the tenant's service user when the owner is erased | `SELECT count(*) FROM documents WHERE tenant_id = :tenant_id AND owner_user_id = :user_id` | 0 | `0002_documents` |
| PostgreSQL | `document_versions` | `created_by_user_id` | anonymise: reassigned to the tenant's service user | `SELECT count(*) FROM document_versions WHERE tenant_id = :tenant_id AND created_by_user_id = :user_id` | 0 | `0002_documents` |
| PostgreSQL | `jobs` | `created_by_user_id`, `idempotency_key` | set `created_by_user_id` to NULL and overwrite `idempotency_key` with `erased.<job_id>` | `SELECT count(*) FROM jobs WHERE tenant_id = :tenant_id AND (created_by_user_id = :user_id OR idempotency_key NOT LIKE 'erased.%' AND created_by_user_id IS NULL AND finished_at < now() - interval '30 days')` | 0 | `0003_jobs_runs` |
| PostgreSQL | `jobs`, `runs`, `run_events` | all columns | row delete by cascade from the document | `SELECT count(*) FROM jobs WHERE tenant_id = :tenant_id AND document_id = :document_id` | 0 | `0003_jobs_runs` |
| PostgreSQL | `rights_requests` | `subject_user_id`, `subject_reference`, `subject_contact_hmac` | set to NULL once the account is erased; the request row itself is retained as the proof that it was answered, then deleted on schedule | `SELECT count(*) FROM rights_requests WHERE tenant_id = :tenant_id AND (subject_user_id = :user_id OR subject_contact_hmac = :contact_hmac)` | 0 | `0004_rights` |
| PostgreSQL | `erasure_register` | `target_ref` | retained as evidence; deleted 36 months after `verified_at` | `SELECT count(*) FROM erasure_register WHERE tenant_id = :tenant_id AND verified_at < now() - interval '1095 days'` | 0 | `0004_rights` |
| PostgreSQL | `rights_request_steps` | every step of the request | no step may remain unproven — this is what makes the whole erasure reportable | `SELECT count(*) FROM rights_request_steps WHERE tenant_id = :tenant_id AND request_id = :request_id AND NOT (state = 'done' AND verified AND verification_result_count = 0)` | 0 | `0004_rights` |
| PostgreSQL | `retention_policies`, `retention_purge_runs` | no personal-data column | not erased — deleting the policy or the sweep record would delete the proof that the data was purged on schedule | `SELECT count(*) FROM retention_purge_runs WHERE tenant_id = :tenant_id AND resume_cursor IS NOT NULL AND state = 'succeeded'` | 0 (a finished sweep holds no cursor, so no reference to a purged row survives) | `0005_retention` |
| PostgreSQL | `audit_log` | `actor_pseudonym`, `source_ip_prefix_hmac` | **not erased on request**: retained 12 months under the legal-obligation basis, stored as a pseudonym. Erasure breaks the link instead, by anonymising the `users` row that could resolve the hash. The subject is told this limit explicitly. | `SELECT count(*) FROM audit_log a WHERE a.tenant_id = :tenant_id AND (a.expires_at <= now() OR EXISTS (SELECT 1 FROM users u WHERE u.tenant_id = a.tenant_id AND u.audit_pseudonym = a.actor_pseudonym AND u.user_id = :user_id AND u.erased_at IS NOT NULL))` | 0 | `0006_audit_log` |
| Object storage | document, quarantine and Document IR objects | bytes | delete **every object version** under `documents.storage_key` and every `ir_storage_key`, quarantine included | `scripts/erasure-e2e-test.sh` issues a HEAD per known key and counts the responses that are not 404 | 0 | `0002_documents` |
| Object storage | export objects | rendered exports | delete every export object and revoke its link | HEAD per export key counted as above | 0 | `0002_documents` |
| Redis | cache entries | cached read results | delete by key prefix — **TTL alone is not erasure** | `SCAN MATCH docagent:{tenant_id}:*:{document_id}:*` counted | 0 keys | `0002_documents` |
| RabbitMQ | job queues and DLQ | job reference messages | drain or discard the referencing messages (references only, never content) | queue and dead-letter depth for the job reference | 0 | `0003_jobs_runs` |
| Qdrant *(optional, P2)* | chunk collection | vectors and chunk metadata | **real point deletion** filtered by `tenant_id` + `document_id` — never a soft flag | filtered point count for that filter | 0 | `0002_documents` |
| Logs / traces | telemetry | must never have contained content | nothing to erase; a hit is an incident, not a cleanup task | `scripts/log-leak-test.sh` searches for the canary planted in the test document | 0 matches | `0006_audit_log` |
| Backups | volume snapshots | whatever the scope covers | cannot be edited in place → **erasure replay on restore**, driven by the `erasure_register` rows whose `backup_replay_required` is true | `scripts/restore-drill.sh` replays the register over the restored copy and re-runs every query above | 0 for every query | `0002_documents` |

## Per-store erasure obligations

Erasing the source of truth is not erasure. Each store needs its own action and its own proof:

| Store | Erasure action | How it is verified |
| --- | --- | --- |
| PostgreSQL | row delete, or column anonymise where a foreign key must survive | `SELECT` by `tenant_id`+`document_id` returns 0 rows |
| Object storage | delete every object version, including quarantine and exports | object HEAD returns 404 for every known key |
| Redis | delete by key prefix; TTL alone is **not** erasure | `SCAN` for the key pattern returns nothing |
| RabbitMQ | drain or discard referencing messages; references only, never content | queue and DLQ depth for the reference is 0 |
| Qdrant *(optional)* | **real point deletion** by `tenant_id`+`document_id` — vectors are personal data | filtered count returns 0 |
| Logs / traces | must never have contained content; a hit is an incident | `scripts/log-leak-test.sh` finds no canary |
| Backups | cannot be edited in place → **erasure replay on restore** | `scripts/restore-drill.sh` replays the register and verifies |

## Rules

- **Every store in the table above must appear**, including optional ones when enabled. A store
  added without a row is a P0 defect; `erasure-e2e-test.sh` enumerates this file so an omission
  fails the gate loudly instead of passing silently.
- An erasure that cannot be verified is **not** complete: the request stays open, access stays
  blocked, and the failure is reported.
- Backups are the asymmetry: a restore can resurrect erased data, so the erasure register is
  replayed against every restored copy before it is used. See `infra/backup/`.
- A verification query returns **counts or booleans, never content** — a proof that quotes the
  data it checked would itself be a leak.
- Deleting a vector is not optional because the index is "just a cache": Qdrant is never the
  source of truth, but it is personal data.

## Related

- [`retention.md`](retention.md) — duration, legal basis and end-of-life action
- [`../../scripts/erasure-e2e-test.sh`](../../scripts/erasure-e2e-test.sh) — the end-to-end gate
- [`../../scripts/restore-drill.sh`](../../scripts/restore-drill.sh) — erasure replay on restore
- [`../../docs/runbooks/10-erasure-job-stuck.md`](../../docs/runbooks/10-erasure-job-stuck.md)

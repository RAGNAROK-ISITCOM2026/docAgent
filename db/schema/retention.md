# db/schema/retention.md — retention policy register

> Phase: P0 — this register must be filled **before** the first real document is accepted.

**State: filled for the P0 schema (revisions `0001_tenancy` … `0006_audit_log`).** Every row
below was added by the migration that creates the column, in the same change. A migration that
adds a column holding personal data without its row here is refused by
`scripts/migrate-check.sh` — the gate reads this file and requires the migration's revision id
in the `Added by` column. Durations are the platform defaults; a tenant may shorten one through
a `retention_policies` row (`0005_retention`), never lengthen it past the ceiling below.

## How a row is added

1. `scripts/migrate-new.sh <slug> --personal-data` scaffolds the migration with
   `TODO(retention)` in its docstring.
2. You add the row here, citing the migration's **revision id** (equal to the file stem, e.g.
   `0007_add_document_versions`).
3. You add the matching row to [`erasure.md`](erasure.md) — both are required, never one.
4. `scripts/migrate-check.sh --json` passes only when no `TODO(retention)` survives and the
   revision id appears in both files.

## Register

| Store | Table | Column | Personal data | Legal basis | Retention duration | Clock starts at | End-of-life action | Added by (revision) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| PostgreSQL | `tenants` | `tenant_name`, `slug`, `data_region` | no — organisation data | contract | life of the tenant + 36 months | `closed_at` | delete | `0001_tenancy` |
| PostgreSQL | `users` | `email` | **yes** — direct identifier | contract | membership + 90 days | `users.erased_at` | anonymise | `0001_tenancy` |
| PostgreSQL | `users` | `full_name` | **yes** — direct identifier | contract | membership + 90 days | `users.erased_at` | anonymise | `0001_tenancy` |
| PostgreSQL | `users` | `external_subject` | **yes** — IdP subject | contract | membership + 90 days | `users.erased_at` | anonymise | `0001_tenancy` |
| PostgreSQL | `users` | `locale` | **yes** — preference about a person | contract | membership + 90 days | `users.erased_at` | anonymise | `0001_tenancy` |
| PostgreSQL | `users` | `last_seen_at` | **yes** — activity trace | legitimate_interests | 90 days | write | delete | `0001_tenancy` |
| PostgreSQL | `users` | `audit_pseudonym` | **yes** — pseudonym, re-identifiable | legal_obligation | 12 months after erasure (matches `audit_log`) | `users.erased_at` | delete | `0001_tenancy` |
| PostgreSQL | `memberships` | `user_id`, `granted_by_user_id`, `role`, `reason_code` | **yes** — pseudonymous, links a person to a role | contract | 12 months | `membership_revoked_at` | delete | `0001_tenancy` |
| PostgreSQL | `documents` | `original_filename` | **yes** — free text, routinely names a person or a case | contract | 36 months (tenant policy may shorten) | `created_at` | delete | `0002_documents` |
| PostgreSQL | `documents` | `storage_bucket`, `storage_key`, `storage_object_version` | **yes** — may embed the file name | contract | 36 months | `created_at` | delete | `0002_documents` |
| PostgreSQL | `documents` | `content_sha256` | **yes** — hash of personal data, still linkable | contract | 36 months | `created_at` | delete | `0002_documents` |
| PostgreSQL | `documents` | `owner_user_id` | **yes** — pseudonymous | contract | with the user, not the document | `users.erased_at` | anonymise | `0002_documents` |
| PostgreSQL | `documents` | `sensitivity`, `legal_basis`, `purpose`, `rag_enabled` | no — classification about the document | legal_obligation | 36 months | `created_at` | delete | `0002_documents` |
| PostgreSQL | `document_versions` | `content_sha256`, `ir_storage_key`, `ir_sha256` | **yes** — hashes of and pointers to personal data | contract | 36 months | `version_superseded_at` | delete | `0002_documents` |
| PostgreSQL | `document_versions` | `created_by_user_id` | **yes** — pseudonymous | contract | with the user | `users.erased_at` | anonymise | `0002_documents` |
| PostgreSQL | `document_blocks` | `content_sha256`, `source_page_sha256`, `ir_storage_key` | **yes** — hashes of and pointers to document content | contract | same as the version | `version_superseded_at` | delete | `0002_documents` |
| PostgreSQL | `document_blocks` | `page_no`, `block_index`, `bbox_*`, `char_count`, `lang`, `ocr_*` | **yes** — structural metadata derived from personal data | contract | same as the version | `version_superseded_at` | delete | `0002_documents` |
| PostgreSQL | `jobs` | `created_by_user_id` | **yes** — pseudonymous | contract | 12 months | `job_finished_at` | anonymise | `0003_jobs_runs` |
| PostgreSQL | `jobs` | `idempotency_key` | **yes** — client text, may embed a file name | contract | 30 days (retry window is 24 h) | `job_finished_at` | delete | `0003_jobs_runs` |
| PostgreSQL | `jobs` | row (type, state, timings, codes) | no — codes and counters | legitimate_interests | 12 months | `job_finished_at` | delete | `0003_jobs_runs` |
| PostgreSQL | `runs` | row (measurements, provider, model, codes) | no — counters and codes | legitimate_interests | 12 months | `job_finished_at` | delete | `0003_jobs_runs` |
| PostgreSQL | `run_events` | row (`event_type`, `detail_code`, `payload_ref`) | no — references only, never content | legitimate_interests | 90 days | `occurred_at` | delete | `0003_jobs_runs` |
| PostgreSQL | `rights_requests` | `subject_user_id` | **yes** — pseudonymous | legal_obligation | 36 months | `request_closed_at` | anonymise | `0004_rights` |
| PostgreSQL | `rights_requests` | `subject_reference` | **yes** — tenant-side subject reference | legal_obligation | 36 months | `request_closed_at` | delete | `0004_rights` |
| PostgreSQL | `rights_requests` | `subject_contact_hmac` | **yes** — keyed hash of a contact point | legal_obligation | 36 months | `request_closed_at` | delete | `0004_rights` |
| PostgreSQL | `rights_request_steps` | row (store, action, state, proof) | no — proof metadata | legal_obligation | 36 months | `request_closed_at` | aggregate | `0004_rights` |
| PostgreSQL | `erasure_register` | `target_ref`, `verification_query`, counts | **yes** — references the erased subject's rows | legal_obligation | 36 months — must outlive the backup rotation it is replayed against | `verified_at` | delete | `0004_rights` |
| PostgreSQL | `retention_policies` | row (configuration) | no — configuration | legal_obligation | while active, then 36 months | `superseded_at` | delete | `0005_retention` |
| PostgreSQL | `retention_purge_runs` | row (counts, cursor, proof) | no — counts and an opaque cursor | legal_obligation | 36 months | `job_finished_at` | delete | `0005_retention` |
| PostgreSQL | `audit_log` | `actor_pseudonym` | **yes** — pseudonym, re-identifiable by the tenant | legal_obligation | **12 months**, enforced in-row by `expires_at` and the immutability trigger | `occurred_at` | delete | `0006_audit_log` |
| PostgreSQL | `audit_log` | `source_ip_prefix_hmac` | **yes** — keyed hash of a truncated network prefix | legal_obligation | 12 months | `occurred_at` | delete | `0006_audit_log` |
| PostgreSQL | `audit_log` | `object_ref`, `correlation_id`, `job_id`, `run_id`, `action`, `outcome` | **yes** — linkable to the actor's row | legal_obligation | 12 months | `occurred_at` | delete | `0006_audit_log` |
| Object storage (VersityGW) | document objects | bytes, quarantine objects, Document IR payloads | **yes** — the document itself | contract | 36 months, every object version | document `created_at` | delete | `0002_documents` |
| Object storage (VersityGW) | export objects | rendered exports | **yes** | contract | 30 days | export `created_at` | delete | `0002_documents` |
| Redis | cache entries | key `tenant_id`+`user_id`+ACL version+corpus | **yes** — cached read results | legitimate_interests | **TTL mandatory, max 1 hour** | write | delete (TTL expiry plus prefix invalidation on any ACL change) | `0002_documents` |
| RabbitMQ | job queues and DLQ | job reference messages — references only | no — never content or personal data | contract | queue TTL 24 h, DLQ 7 days | enqueue | delete | `0003_jobs_runs` |
| Qdrant *(optional, P2)* | chunk collection | vectors, chunk metadata filters | **yes** — vectors are personal data | contract | same as the document | document `created_at` | delete (real point deletion) | `0002_documents` — the chunk inventory arrives with the P2 migration and adds its own rows |
| Logs / traces | telemetry | `correlation_id`, `run_id`, `tenant_id`, codes | no — identifiers only, content never logged | legitimate_interests | 30 days | emit | delete | `0006_audit_log` |
| Backups | volume snapshots | whatever the scope covers | **yes** | legal_obligation | 35 days rotation | snapshot | delete, plus erasure replay on every restore | `0002_documents` |

`Store` is not only PostgreSQL. Every store that can hold a copy needs its own rows, because a
retention policy that covers the source of truth and forgets the cache is not a policy:

| Store | What may hold personal data | Who owns the row |
| --- | --- | --- |
| PostgreSQL | tables and columns | the migration that creates them |
| Object storage (VersityGW) | document bytes, quarantine objects, exports | the service that writes the object |
| Redis | cache entries keyed by `tenant_id`+`user_id`+ACL version+corpus | **TTL is mandatory**; no entry without one |
| RabbitMQ | references only — never content | queue TTL and DLQ policy |
| Qdrant *(optional)* | vectors, chunk text, metadata filters | **vectors are personal data**: same retention as their document |
| Logs / traces | identifiers only — never content | the telemetry retention policy |
| Backups | whatever the scope covers | `infra/backup/`, plus the erasure replay rule |

## Rules

- **No column holding personal data without a row here.** Enforced, not advisory.
- **Unknown sensitivity is treated as Sensitive**, and an unknown retention duration blocks the
  column — fail closed, never "decide later".
- A retention duration needs a **legal basis and a purpose**. Without both, the corpus is blocked.
- `End-of-life action` is one of: `delete`, `anonymise`, `pseudonymise`, `aggregate`. "Keep
  indefinitely" is not an action and is not accepted.
- Changing a duration is itself a migration, with its own revision id in `Added by`.
- A new store added to the table above without rows in this register is a P0 defect.

## Related

- [`erasure.md`](erasure.md) — the matching erasure action and its verification query
- [`../migrations/README.md`](../migrations/README.md) — the migration gate
- [`../../scripts/migrate-check.sh`](../../scripts/migrate-check.sh) — the executable gate
- [`../../infra/backup/README.md`](../../infra/backup/README.md) — erasure replay over backups

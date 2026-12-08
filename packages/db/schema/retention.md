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
| PostgreSQL | `documents` | `original_filename` | **yes** — free text, routinely names a person or a case; **nullable, and the API writes NULL** — this plane keeps no filename, the column exists only for a tenant that chooses to retain one under its own basis | contract | 36 months (tenant policy may shorten) | `created_at` | delete | `0002_documents` |
| PostgreSQL | `documents` | `storage_bucket`, `storage_key`, `storage_object_version` | **yes** — may embed the file name | contract | 36 months | `created_at` | delete | `0002_documents` |
| PostgreSQL | `documents` | `content_sha256` | **yes** — hash of personal data, still linkable | contract | 36 months | `created_at` | delete | `0002_documents` |
| PostgreSQL | `documents` | `owner_user_id` | **yes** — pseudonymous | contract | with the user, not the document | `users.erased_at` | anonymise | `0002_documents` |
| PostgreSQL | `documents` | `lifecycle_state`, `quarantine_state` | no — two separate classifications about the document: the **lifecycle** (read by `policy/acl.py`) and the **antivirus scan**. Distinct by design; three of the scan's five values are not lifecycle states at all | legal_obligation | 36 months | `created_at` | delete | `0002_documents` |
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
| PostgreSQL | `rights_requests` | `target_document_id` | **yes** — pseudonymous reference to the requested document | legal_obligation | 36 months after request closure | `closed_at` | delete | `0019_rights_request_intake` |
| PostgreSQL | `rights_request_steps` | row (store, action, state, proof) | no — proof metadata | legal_obligation | 36 months | `request_closed_at` | aggregate | `0004_rights` |
| PostgreSQL | `erasure_register` | `target_ref`, `verification_query`, counts | **yes** — references the erased subject's rows | legal_obligation | 36 months — must outlive the backup rotation it is replayed against | `verified_at` | delete | `0004_rights` |
| PostgreSQL | `retention_policies` | row (configuration) | no — configuration | legal_obligation | while active, then 36 months | `superseded_at` | delete | `0005_retention` |
| PostgreSQL | `retention_purge_runs` | row (counts, cursor, proof) | no — counts and an opaque cursor | legal_obligation | 36 months | `job_finished_at` | delete | `0005_retention` |
| PostgreSQL | `run_documents` | row (`run_id`, `document_id`, `added_at`) | no — a pair of opaque resource ids, references only, never content; treated as `run_events` is | contract | with its parents, by cascade from either; effective duration is the **shorter**, the run's 12 months | run `finished_at` | delete | `0011_run_documents` |
| PostgreSQL | `run_claims` | row (`holder`, `attempt`, lease and settled timestamps) | no — `holder` is a worker **service** identity, constrained to a service-id shape so a person's id cannot be written there; no document reference, no payload, no free text | legitimate_interests | **settled: 7 days** — it must outlive the longest redelivery window (RabbitMQ DLQ, 7 days) or a late message would re-execute a finished run; **unsettled: released by `lease_expires_at`**, removed with the run | `settled_at` | delete | `0010_run_claims` |
| PostgreSQL | `idempotency_records` | `response_json` | **yes** — the stored response body, keyed to a user; bounded to 16 KiB by CHECK so it cannot become a document store | contract | **24 hours**, enforced in-row by `expires_at` | `created_at` | delete | `0009_api_plane_tables` |
| PostgreSQL | `idempotency_records` | `user_id`, `client_key`, `request_hash` | **yes** — pseudonymous; client text may embed a file name | contract | 24 hours | `created_at` | delete | `0009_api_plane_tables` |
| PostgreSQL | `reports` | `storage_key`, `content_sha256` | **yes** — pointer to and hash of reviewed output about a document | contract | 36 months | document `created_at` | delete | `0009_api_plane_tables` |
| PostgreSQL | `reports` | `approved_by_user_id` | **yes** — pseudonymous; the art. 22 reviewer | legal_obligation | with the user | `users.erased_at` | anonymise | `0009_api_plane_tables` |
| PostgreSQL | `run_commands` | `payload_ref`, `plan_ref`, `roles`, `acl_version` | **yes** — `payload_ref` points at the user's question in object storage; the question is never a column here | contract | 7 days after the run ends | run `finished_at` | delete, with the referenced object | `0009_api_plane_tables` |
| PostgreSQL | `provider_activations` | row (provider, mode, region, flags, refs) | no — the tenant's authorisation record; names no data subject | legal_obligation | life of the tenant + 36 months — it must outlive the processing it authorised | `revoked_at` | delete | `0009_api_plane_tables` |
| PostgreSQL | `provider_activations` | `activated_by_user_id`, `revoked_by_user_id` | **yes** — pseudonymous; the named human who authorised a transfer | legal_obligation | with the user | `users.erased_at` | anonymise | `0009_api_plane_tables` |
| PostgreSQL | `run_commands` | `payload` | **yes** — the user's question inline (≤ 2000 chars), the caller's roles, the policy snapshot and plan; read by the API only, never logged, never on the queue | contract | 7 days after the run ends | run `finished_at` | delete (the row is the whole store: no object behind it) | `0020_run_payload_activations` |
| PostgreSQL | `provider_activations` | `endpoint_url`, `dpa_on_file`, `displayed_text_hash`, `retention_days` | no — configuration of the tenant's authorisation record | legal_obligation | life of the tenant + 36 months | `revoked_at` | delete | `0020_run_payload_activations` |
| PostgreSQL | `provider_activations` | `confirmed_by` | **yes** — pseudonymous identifier of the admin who confirmed | legal_obligation | with the user | `users.erased_at` | anonymise | `0020_run_payload_activations` |
| PostgreSQL | `document_acl` | `principals` | **yes** — pseudonymous; records which people may read a document | contract | with the document | document `created_at` | delete by cascade; an erased user is additionally removed from every array | `0008_acl_and_corpus` |
| PostgreSQL | `document_acl` | `updated_by_user_id` | **yes** — pseudonymous | contract | with the user | `users.erased_at` | anonymise | `0008_acl_and_corpus` |
| PostgreSQL | `document_acl` | `corpus_id`, `acl_version`, `roles_allowed`, `rag_enabled` | no — authorization configuration | legitimate_interests | with the document | document `created_at` | delete | `0008_acl_and_corpus` |
| PostgreSQL | `acl_versions` | `version`, `reason_code` | no — a monotonic counter | legitimate_interests | life of the tenant | `tenants.closed_at` | delete | `0008_acl_and_corpus` |
| PostgreSQL | `acl_versions` | `bumped_by_user_id` | **yes** — pseudonymous | contract | with the user | `users.erased_at` | anonymise | `0008_acl_and_corpus` |
| PostgreSQL | `corpus_document_types` | `corpus_id`, `document_type`, `active` | no — the tenant's own classification vocabulary, never a value from a document | legal_obligation | life of the corpus + 36 months — the basis a corpus was processed under must stay answerable as long as its documents | corpus deactivated | delete | `0008_acl_and_corpus` |
| PostgreSQL | `corpus_document_types` | `configured_by_user_id` | **yes** — pseudonymous | contract | with the user | `users.erased_at` | anonymise | `0008_acl_and_corpus` |
| PostgreSQL | `legal_basis_per_document_type` | row (`document_type`, `basis_ref`, `basis`, `purposes`, `consent_proof_ref`, `art14_notice_ref`, `registered_at`, `withdrawn_at`) | no — the tenant's art. 6 register; the refs point at records held elsewhere and name no data subject | legal_obligation | life of the tenant + 36 months — the basis a document was processed under must stay answerable after the document is erased | `tenants.closed_at` | delete, by cascade when the `tenants` row is deleted | `0016_legal_basis_register` |
| PostgreSQL | `legal_basis_per_document_type` | `registered_by_user_id` | **yes** — pseudonymous; the named human who recorded the basis | legal_obligation | with the user | `users.erased_at` | anonymise | `0016_legal_basis_register` |
| PostgreSQL | `runs` | `review_note`, `reviewed_by` | **yes** — reviewer free text that may quote the document; the reviewer's pseudonymous user id | contract | with the run row: 12 months (the `runs` rule above) | `job_finished_at` | delete with the run | `0017_run_projection_and_review` |
| PostgreSQL | `report_versions` | row (`report`, `decisions`) | **yes** — generated sections that quote the document | contract | 30 days | `created_at` | delete | `0018_run_outputs` |
| PostgreSQL | `report_versions` | `decided_by`, `note` (plus `reason_key`, `restored_from`, `patch_id`) | **yes** — pseudonymous id of the reviewer who patched or restored, and the reviewer's own free-text note | contract | 30 days, with the row | `created_at` | delete | `0021_report_version_attribution` |
| PostgreSQL | `export_artifacts` | row (`content`, `manifest`, `requested_by`, `requested_by_user_id`, `requested_roles`) | **yes** — rendered report sections quoting the document, their sources, and the requester's identity. Since ADR 0022, an export in the `original` PDF theme embeds a **full copy of the source PDF's pages** in `content`; the same 7 days apply to that embedded original, which is therefore held twice (object storage, 36 months; this row, 7 days) | contract | 7 days, including any embedded original | `expires_at` (default `created_at + 7 days`) | delete (`postgres.export_artifacts` purge) | `0022_export_artifacts` |
| PostgreSQL | `upload_sessions` | row (`upload_id`, `run_id`, `object_store_uri`, status and timing metadata) | **yes** — object pointer and linkable upload-activity identifiers | contract | 7 days | `created_at`; `expires_at` defaults to `created_at + 7 days` | delete once `expires_at` has passed | `0023_upload_sessions` |
| PostgreSQL | `assistant_messages` | row (`text`, `owner_subject`, `owner_user_id`, `citations`, `served_blocks`, `action`, `document_id`) | **yes** — the user's own words, a generated reply that may quote a document, the asker's pseudonymous handle and the document blocks the reply was allowed to cite | contract (proposed; **not yet validated** by operator/tenant) | **7 days** | `created_at`; the API writes `expires_at = created_at + 7 days` and a CHECK forbids anything later; every read excludes expired rows | delete (`postgres.assistant_messages` purge) once `expires_at` has passed — the purge sweep is **not yet scheduled** (`docs/compliance/12-dpia-screening.md`, "No retention purge job"), so until it runs expired rows are unreadable but still on disk | `0024_assistant_messages` |
| PostgreSQL | `findings` | row (`summary`, `resolution_note`, `evidence`) | **yes** — document-derived or reviewer-written prose | contract | 30 days | `detected_at` | delete | `0018_run_outputs` |
| PostgreSQL | `run_analyses` | row (`claims`) | **yes** — claims quote the document | contract | 30 days | `created_at` | delete | `0018_run_outputs` |
| PostgreSQL | `agui_event_journal` | row (`run_id`, `event_type`, `step_code`, `progress_ratio`, `error_code`, `correlation_id`) | **yes** — linkable activity data; codes and opaque identifiers only, never content | legitimate_interests | **7 days**, enforced in-row by `expires_at` and the append-only trigger | `occurred_at` | delete | `0007_agui_event_journal` |
| PostgreSQL | `audit_log` | `actor_pseudonym` | **yes** — pseudonym, re-identifiable by the tenant | legal_obligation | **12 months**, enforced in-row by `expires_at` and the immutability trigger | `occurred_at` | delete | `0006_audit_log` |
| PostgreSQL | `audit_log` | `source_ip_prefix_hmac` | **yes** — keyed hash of a truncated network prefix | legal_obligation | 12 months | `occurred_at` | delete | `0006_audit_log` |
| PostgreSQL | `audit_log` | `object_ref`, `correlation_id`, `job_id`, `run_id`, `action`, `outcome` | **yes** — linkable to the actor's row | legal_obligation | 12 months | `occurred_at` | delete | `0006_audit_log` |
| Object storage | document objects (VersityGW) | bytes, quarantine objects, Document IR payloads | **yes** — the document itself | contract | 36 months, every object version | document `created_at` | delete | `0002_documents` |
| Object storage | export artefact objects (VersityGW) | rendered export bytes at `exports/{tenant_id}/{run_id}/{export_id}/v{export_version}/export.{ext}` | **yes** — the reviewed output about a document; the key itself carries `tenant_id`, `run_id` and `export_id` | contract | **7 days** | `ExportManifest.exported_at` | delete **every version**, not only the newest | `0011_run_documents` is the erasure pivot; there is **no migration** — the key is minted in code by `export/manifest.py:artifact_key()` |
| Object storage | export manifest sidecar (VersityGW) | `manifest.json` at the same `v{export_version}/` prefix as the artefact it describes | **yes** — carries `requested_by_id`, the reviewer's pseudonymous id, and every source document id, version and content hash | contract | **7 days** — the same clock as its artefact; a manifest that outlives the bytes it describes is an orphan audit record pointing at nothing | `ExportManifest.exported_at` | delete in the same prefix sweep as its artefact | `0011_run_documents` is the erasure pivot; there is **no migration** — the key is `artifact_key(..., name=MANIFEST_NAME)` |
| Object storage | export download link | signed URL issued on request | **yes** — a bearer capability over the artefact | contract | **15 minutes** | link issued | revoke | not an object and not a column: issued and revoked by the API. Carried here so the 7-day object and the 15-minute link are never collapsed into one duration |
| Redis | cache entries | key `tenant_id`+`user_id`+ACL version+corpus | **yes** — cached read results | legitimate_interests | **TTL mandatory, max 1 hour** | write | delete (TTL expiry plus prefix invalidation on any ACL change) | `0002_documents` |
| RabbitMQ | job queues and DLQ | job reference messages — references only | no — never content or personal data | contract | queue TTL 24 h, DLQ 7 days | enqueue | delete | `0003_jobs_runs` |
| Qdrant | chunk collection *(optional, P2)* | vectors, chunk metadata filters | **yes** — vectors are personal data | contract | same as the document | document `created_at` | delete (real point deletion) | `0002_documents` — the chunk inventory arrives with the P2 migration and adds its own rows |
> **`LangGraph` / `langgraph.checkpoints` was removed from this register on 2026-12-03, not
> marked.** It had a row describing a 7-day duration for data nothing holds: no migration creates
> a checkpoint relation, nothing in `worker-agent` writes one, and its erasure proof counted
> `run_checkpoint_refs`, a table that does not exist. A retention row for an absent store is the
> same defect class as a store with no row - it makes a purge reportable as clean when there was
> never anything to sweep. Removal rather than a "not provisioned" marker is the whole team's
> single resolution: `app/privacy/retention.py`, `app/privacy/stores.py` and
> `scripts/erasure-e2e-test.sh` each dropped it in the same wave, and `stores.py` is the canonical
> family list this register defers to. **When a checkpoint store is built it must arrive with its
> own rows here and in [`erasure.md`](erasure.md), in the same change.**
| Worker temp | scratch space | page images, intermediate OCR text | **yes** — the document itself, in pieces | contract | end of job (temporary filesystem; 1 hour ceiling) | job start | delete | `0003_jobs_runs` |
| Tinyauth | account and sessions | login identity, session records | **yes** — direct identifier | contract | usage period + 30 days | account disabled | delete | `0001_tenancy` |
| Provider | provider-side copies | whatever the activated mode sent | **yes** | contract | **the provider's own stated retention** — recorded per provider in `docs/compliance/07-subprocessors.md`, never assumed | request sent | deletion request (mode C) or recorded statement (mode B) | `0002_documents` |
| Logs / traces | telemetry | `correlation_id`, `run_id`, `tenant_id`, codes | no — identifiers only, content never logged | legitimate_interests | 30 days | emit | delete | `0006_audit_log` |
| Backups | volume snapshots | whatever the scope covers | **yes** | legal_obligation | 35 days rotation | snapshot | delete, plus erasure replay on every restore | `0002_documents` |

`Store` is not only PostgreSQL. Every store that can hold a copy needs its own rows, because a
retention policy that covers the source of truth and forgets the cache is not a policy:

| Store | What may hold personal data | Who owns the row |
| --- | --- | --- |
| PostgreSQL | tables and columns | the migration that creates them |
| Object storage | document bytes, quarantine objects, exports (VersityGW) | the service that writes the object |
| Redis | cache entries keyed by `tenant_id`+`user_id`+ACL version+corpus | **TTL is mandatory**; no entry without one |
| RabbitMQ | references only — never content | queue TTL and DLQ policy |
| Qdrant | vectors, chunk text, metadata filters *(optional)* | **vectors are personal data**: same retention as their document |
| Worker temp | page images and intermediate text | destroyed at end of job; the temporary filesystem is the backstop |
| Tinyauth | account rows and sessions | its own store, under its own credential |
| Provider | whatever the activated mode sent | **the provider's** retention, recorded per provider — not ours to set |
| Logs / traces | identifiers only — never content | the telemetry retention policy |
| Backups | whatever the scope covers | `infra/backup/`, plus the erasure replay rule |

## Rules

- **No column holding personal data without a row here.** Enforced, not advisory.
- The `Store` cell is a **bare store-family name**. `scripts/erasure-e2e-test.sh`
  normalises it to lowercase letters only and fails on a name its `STORE_ALIAS` cannot
  map, so a parenthetical note like `*(optional, P2)*` belongs in the next column, never
  in this one. The canonical family list is `services/api/app/privacy/stores.py`.

- **Unknown sensitivity is treated as Sensitive**, and an unknown retention duration blocks the
  column — fail closed, never "decide later".

- **The export retention clock, and what populates it.** `ExportManifest.expires_at` is the
  in-record copy of the row above, and it was nullable with nothing writing it. The clock is
  `exported_at + 7 days`, and the field is populated by **the caller of `build_manifest()` in the
  export consumer** — not by the sink and not by the API. `build_manifest` already accepts
  `expires_at`, so nothing new is needed beyond passing `clock.now() + 7 days`; the duration is
  read from `objects.exports` in `services/api/app/privacy/retention.py`, never written as a
  literal in the export code, so this register stays the single authority. A manifest written with
  `expires_at` still `None` is a retention failure, not a default: the sink must refuse it, because
  an artefact whose own record cannot say when it dies is an object with no end of life. The
  **15-minute link is a separate clock** on a separate row and never substitutes for the 7 days:
  an expired link leaves the object fully present.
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

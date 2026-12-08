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
erasure happens — it is the query that proves it did. A store whose verification query is missing
or cannot run is a **failed** erasure, not an unverified one, and the subject's request stays open
with access blocked.

**What actually runs, as of 2026-12-03 — read this before trusting a row.** This file previously
said `scripts/erasure-e2e-test.sh` "runs these queries after an erasure request and fails if any
returns a row". It does not. That script parses this register's **`Store` column only**, to
enumerate store families; it has no code path that executes the SQL in the verification column,
and it has never been run against a cluster. So for most of this register's life the queries were
reviewed by reading and executed by nothing — which is how a count over a table named
`run_checkpoint_refs` sat in the LangGraph row while no migration had ever created it.

Two gates exist now, and neither is the third one that is still missing. (Stated as a list, not a
table: every markdown table in this file has its first column read as a store-family name, by
both `scripts/erasure-e2e-test.sh` and `services/api/tests/unit/test_store_vocabulary.py`, so a
table about anything else would register four stores that do not exist.)

1. `db/tests/test_erasure_register_queries.py` — proves every table and column named in a query
   below **exists** in the schema the migrations declare, and that every query returns a count or
   an opaque-id list. Runs in the `db` suite.
2. `scripts/erasure-e2e-test.sh` — proves every **store family** named below has a verification
   step and a finite retention row. Written; **has never been executed**, and no workflow invokes
   it. **[NEEDS-HOST]**
3. *Missing entirely* — that the queries below return 0 **against a real database after a real
   erasure**. Nothing does this.

An identifier check is not an erasure proof. It only guarantees a query *can* run; whether it
returns 0 after an erasure is the thing still unevidenced, and no row here should be read as
saying otherwise.

## Register

| Store | Table | Column | Erasure action | Verification query / check | Expected result | Added by (revision) |
| --- | --- | --- | --- | --- | --- | --- |
| PostgreSQL | `tenants` | `tenant_name`, `slug`, `data_region` | **not erased on a subject request**: organisation data, not personal data, and a data subject has no erasure right over the controller's own record. Deleted when the tenant is closed, after its contents have been erased — the foreign keys from `audit_log` and `provider_activations` are ON DELETE RESTRICT precisely so a close cannot silently destroy evidence | `SELECT count(*) FROM tenants WHERE tenant_id = :tenant_id AND closed_at < now() - interval '1095 days'` | 0 | `0001_tenancy` |
| PostgreSQL | `users` | `email`, `full_name`, `external_subject`, `last_seen_at` | anonymise in place (the row survives so author references stay non-null): `email` becomes `erased+<user_id>@invalid.local`, the others become NULL, `status` becomes `erased` | `SELECT count(*) FROM users WHERE tenant_id = :tenant_id AND user_id = :user_id AND (full_name IS NOT NULL OR external_subject IS NOT NULL OR last_seen_at IS NOT NULL OR email NOT LIKE 'erased+%@invalid.local')` | 0 | `0001_tenancy` |
| PostgreSQL | `users` | `audit_pseudonym` | kept until the audit horizon, then deleted with the row | `SELECT count(*) FROM users WHERE tenant_id = :tenant_id AND user_id = :user_id AND audit_pseudonym IS NOT NULL AND erased_at < now() - interval '365 days'` | 0 | `0001_tenancy` |
| PostgreSQL | `memberships` | all columns | row delete | `SELECT count(*) FROM memberships WHERE tenant_id = :tenant_id AND (user_id = :user_id OR granted_by_user_id = :user_id)` | 0 | `0001_tenancy` |
| PostgreSQL | `documents` | `lifecycle_state` | set to `erased` at the same time `erased_at` is written — `documents_erased_is_consistent` makes the two all-or-nothing, so a half-erased row cannot have one of them lying about the other. `policy/acl.py` denies every action on `erased` before any grant is consulted | `SELECT count(*) FROM documents WHERE tenant_id = :tenant_id AND document_id = :document_id AND (lifecycle_state <> 'erased' OR erased_at IS NULL)` | 0 | `0002_documents` |
| PostgreSQL | `documents` | all columns | row delete (cascades to versions and blocks by composite FK) | `SELECT count(*) FROM documents WHERE tenant_id = :tenant_id AND document_id = :document_id` | 0 | `0002_documents` |
| PostgreSQL | `document_versions` | all columns | row delete by cascade | `SELECT count(*) FROM document_versions WHERE tenant_id = :tenant_id AND document_id = :document_id` | 0 | `0002_documents` |
| PostgreSQL | `document_blocks` | all columns | row delete by cascade | `SELECT count(*) FROM document_blocks WHERE tenant_id = :tenant_id AND document_id = :document_id` | 0 | `0002_documents` |
| PostgreSQL | `documents` | `owner_user_id` | anonymise: reassigned to the tenant's service user when the owner is erased | `SELECT count(*) FROM documents WHERE tenant_id = :tenant_id AND owner_user_id = :user_id` | 0 | `0002_documents` |
| PostgreSQL | `document_versions` | `created_by_user_id` | anonymise: reassigned to the tenant's service user | `SELECT count(*) FROM document_versions WHERE tenant_id = :tenant_id AND created_by_user_id = :user_id` | 0 | `0002_documents` |
| PostgreSQL | `jobs` | `created_by_user_id`, `idempotency_key` | set `created_by_user_id` to NULL and overwrite `idempotency_key` with `erased.<job_id>` | `SELECT count(*) FROM jobs WHERE tenant_id = :tenant_id AND (created_by_user_id = :user_id OR idempotency_key NOT LIKE 'erased.%' AND created_by_user_id IS NULL AND finished_at < now() - interval '30 days')` | 0 | `0003_jobs_runs` |
| PostgreSQL | `jobs`, `runs`, `run_events` | all columns | row delete by cascade from the document | `SELECT count(*) FROM jobs WHERE tenant_id = :tenant_id AND document_id = :document_id` | 0 | `0003_jobs_runs` |
| PostgreSQL | `rights_requests` | `subject_user_id`, `subject_reference`, `subject_contact_hmac` | set to NULL once the account is erased; the request row itself is retained as the proof that it was answered, then deleted on schedule | `SELECT count(*) FROM rights_requests WHERE tenant_id = :tenant_id AND (subject_user_id = :user_id OR subject_contact_hmac = :contact_hmac)` | 0 | `0004_rights` |
| PostgreSQL | `rights_requests` | `target_document_id` | retained as legal-obligation evidence for a document-scoped rights request; deleted with the request after its 36-month post-closure retention period | `SELECT count(*) FROM rights_requests WHERE tenant_id = :tenant_id AND target_document_id = :document_id AND closed_at < now() - interval '1095 days'` | 0 | `0019_rights_request_intake` |
| PostgreSQL | `erasure_register` | `target_ref` | retained as evidence; deleted 36 months after `verified_at` | `SELECT count(*) FROM erasure_register WHERE tenant_id = :tenant_id AND verified_at < now() - interval '1095 days'` | 0 | `0004_rights` |
| PostgreSQL | `rights_request_steps` | every step of the request | no step may remain unproven — this is what makes the whole erasure reportable | `SELECT count(*) FROM rights_request_steps WHERE tenant_id = :tenant_id AND request_id = :request_id AND NOT (state = 'done' AND verified AND verification_result_count = 0)` | 0 | `0004_rights` |
| PostgreSQL | `retention_policies`, `retention_purge_runs` | no personal-data column | not erased — deleting the policy or the sweep record would delete the proof that the data was purged on schedule | `SELECT count(*) FROM retention_purge_runs WHERE tenant_id = :tenant_id AND resume_cursor IS NOT NULL AND state = 'succeeded'` | 0 (a finished sweep holds no cursor, so no reference to a purged row survives) | `0005_retention` |
| PostgreSQL | `run_documents` | all columns | row delete by cascade from **either** parent, so no ordering between the document and run erasure steps can leave an orphan. **Searched from the document side first**: these rows are what tell the erasure which runs' claims, journal entries and exported artefacts must also go — it is the only relation that can answer "which runs touched this document?". It no longer says "checkpoints": that family was removed from this register (see the note below), and naming it here described a sweep step with no target | `SELECT count(*) FROM run_documents WHERE tenant_id = :tenant_id AND document_id = :document_id`, plus `SELECT count(*) FROM run_documents d WHERE d.tenant_id = :tenant_id AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.tenant_id = d.tenant_id AND r.run_id = d.run_id)` | 0 | `0011_run_documents` |
| PostgreSQL | `run_claims` | all columns | row delete by cascade from the run. **Not erased on a subject request independently**: it names a service, not a data subject, so there is nothing to anonymise in place and deleting the row is complete. Settled rows are additionally deleted 7 days after `settled_at` by the retention purge | `SELECT count(*) FROM run_claims c JOIN runs r ON r.tenant_id = c.tenant_id AND r.run_id = c.run_id JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id WHERE c.tenant_id = :tenant_id AND j.document_id = :document_id`, plus `SELECT count(*) FROM run_claims WHERE tenant_id = :tenant_id AND settled_at < now() - interval '7 days'` | 0 | `0010_run_claims` |
| PostgreSQL | `idempotency_records` | all columns | row delete by `tenant_id` + `user_id`; gone within 24 h regardless. `response_json` is the only body-shaped column in the schema, so it is deleted rather than anonymised | `SELECT count(*) FROM idempotency_records WHERE tenant_id = :tenant_id AND (user_id = :user_id OR expires_at <= now())` | 0 | `0009_api_plane_tables` |
| PostgreSQL | `reports` | all columns | row delete by cascade from the document, **plus the object under `storage_key`** — deleting the pointer and leaving the rendered report is not erasure | `SELECT count(*) FROM reports WHERE tenant_id = :tenant_id AND document_id = :document_id`, plus a HEAD per `storage_key` | 0 | `0009_api_plane_tables` |
| PostgreSQL | `reports` | `approved_by_user_id` | anonymise: set to NULL with the user | `SELECT count(*) FROM reports WHERE tenant_id = :tenant_id AND approved_by_user_id = :user_id` | 0 | `0009_api_plane_tables` |
| PostgreSQL | `run_commands` | all columns | row delete by cascade from the run, **plus the object under `payload_ref`** — the user's question lives there, so deleting only the row would leave it | `SELECT count(*) FROM run_commands c JOIN runs r ON r.tenant_id = c.tenant_id AND r.run_id = c.run_id JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id WHERE c.tenant_id = :tenant_id AND j.document_id = :document_id`, plus a HEAD per `payload_ref` | 0 | `0009_api_plane_tables` |
| PostgreSQL | `provider_activations` | `activated_by_user_id`, `revoked_by_user_id` | anonymise: set to NULL. The activation row itself is **not erased** — it is the evidence that an external transfer was authorised, retained under the legal-obligation basis, and it names no data subject | `SELECT count(*) FROM provider_activations WHERE tenant_id = :tenant_id AND (activated_by_user_id = :user_id OR revoked_by_user_id = :user_id)` | 0 | `0009_api_plane_tables` |
| PostgreSQL | `run_commands` | `payload` | row delete by cascade from the run (and with the run on a subject erasure). The question is inline, so the row delete is the complete erasure — no object to HEAD | `SELECT count(*) FROM run_commands c JOIN runs r ON r.tenant_id = c.tenant_id AND r.run_id = c.run_id JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id WHERE c.tenant_id = :tenant_id AND j.document_id = :document_id AND c.payload IS NOT NULL` | 0 | `0020_run_payload_activations` |
| PostgreSQL | `provider_activations` | `confirmed_by` | anonymise: set to NULL with the user; the row is retained as the transfer authorisation record | `SELECT count(*) FROM provider_activations WHERE tenant_id = :tenant_id AND confirmed_by = :user_id` | 0 | `0020_run_payload_activations` |
| PostgreSQL | `document_acl` | all columns | row delete by cascade from the document | `SELECT count(*) FROM document_acl WHERE tenant_id = :tenant_id AND document_id = :document_id` | 0 | `0008_acl_and_corpus` |
| PostgreSQL | `document_acl` | `principals` | per-user: remove the erased user from every grant array in the tenant, so an erased account stops appearing in grants it can no longer use | `SELECT count(*) FROM document_acl WHERE tenant_id = :tenant_id AND :user_id = ANY(principals)` | 0 | `0008_acl_and_corpus` |
| PostgreSQL | `document_acl` | `updated_by_user_id` | anonymise: set to NULL with the user | `SELECT count(*) FROM document_acl WHERE tenant_id = :tenant_id AND updated_by_user_id = :user_id` | 0 | `0008_acl_and_corpus` |
| PostgreSQL | `acl_versions` | `bumped_by_user_id` | anonymise: set to NULL. The counter itself is **not** reset — a reused ACL version would make a stale cached read look current | `SELECT count(*) FROM acl_versions WHERE tenant_id = :tenant_id AND bumped_by_user_id = :user_id` | 0 | `0008_acl_and_corpus` |
| PostgreSQL | `corpus_document_types` | `configured_by_user_id` | anonymise: set to NULL. The mapping row survives — deleting it would retroactively make the corpus's legal basis unanswerable | `SELECT count(*) FROM corpus_document_types WHERE tenant_id = :tenant_id AND configured_by_user_id = :user_id` | 0 | `0008_acl_and_corpus` |
| PostgreSQL | `legal_basis_per_document_type` | `registered_by_user_id` | anonymise: set to NULL. The register row is **not erased** on a subject request — it names no data subject, and deleting it would make the basis an erased document was processed under unanswerable. It is deleted with the tenant, by the `ON DELETE CASCADE` from `tenants` | `SELECT count(*) FROM legal_basis_per_document_type WHERE tenant_id = :tenant_id AND registered_by_user_id = :user_id` | 0 | `0016_legal_basis_register` |
| PostgreSQL | `runs` | `review_note`, `reviewed_by` | document scope: row delete with the run, by the existing cascade from the document (see the `jobs`, `runs`, `run_events` row). Subject scope (the reviewer is erased): set `review_note` to NULL, and reassign `reviewed_by` to a pseudonymous erased-user marker — it **cannot** be set to NULL, because `runs_review_is_complete` refuses a decided run without a reviewer. **NOT IMPLEMENTED: the subject-scope path is a follow-up; no code performs it yet**, so this row's query is the proof that path will owe, not one anything runs today | `SELECT count(*) FROM runs WHERE tenant_id = :tenant_id AND reviewed_by = :user_id` | 0 | `0017_run_projection_and_review` |
| PostgreSQL | `report_versions` | all columns | row delete through `runs -> jobs -> document_id` (`_run_output_spec` in `services/api/app/privacy/erasure_stores.py`), and by the `ON DELETE CASCADE` from `runs`. Subject scope is refused (`scope_not_supported`) | `SELECT count(*) FROM report_versions v JOIN runs r ON r.tenant_id = v.tenant_id AND r.run_id = v.run_id JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id WHERE v.tenant_id = :tenant_id AND j.document_id = :document_id` | 0 | `0018_run_outputs` |
| PostgreSQL | `report_versions` | `decided_by`, `note` | deleted with the row: same document-scope spec and run cascade as the row above. No separate store; the columns never outlive their version | covered by the `report_versions` count above | 0 | `0021_report_version_attribution` |
| PostgreSQL | `export_artifacts` | all columns — `content` may hold a full copy of the source PDF (theme `original`, ADR 0022), so this delete is part of erasing the document itself, not only its derived outputs | row delete through `runs -> jobs -> document_id` (document scope, `services/api/app/privacy/erasure_stores.py`) and by the `ON DELETE CASCADE` from `runs`; subject scope deletes the rows whose `requested_by_user_id` is the subject's `users.user_id` (resolved at insert, because `requested_by` is the forwarded `external_subject` and stops resolving once the `users` row is anonymised) | `SELECT count(*) FROM export_artifacts e JOIN runs r ON r.tenant_id = e.tenant_id AND r.run_id = e.run_id JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id WHERE e.tenant_id = :tenant_id AND j.document_id = :document_id` (document) / `... WHERE tenant_id = :tenant_id AND requested_by_user_id = :subject` (subject) | 0 | `0022_export_artifacts` |
| PostgreSQL | `upload_sessions` | all columns | document-scoped row delete through `runs -> jobs -> document_id`, and by the `ON DELETE CASCADE` from `runs`; subject scope is unsupported because the table records no subject identifier | `SELECT count(*) FROM upload_sessions u JOIN runs r ON r.tenant_id = u.tenant_id AND r.run_id = u.run_id JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id WHERE u.tenant_id = :tenant_id AND j.document_id = :document_id` | 0 | `0023_upload_sessions` |
| PostgreSQL | `assistant_messages` | all columns | document scope: row delete `WHERE document_id = :document_id` (and by the `ON DELETE CASCADE` from `documents`); a reply goes with the user turn it answers (`reply_to` cascade). Subject scope: row delete `WHERE owner_user_id = :subject` (`users.user_id`, resolved at insert from `owner_subject`; NOT NULL, and an asker with no `users` row is refused, so no row escapes this plan) | `SELECT count(*) FROM assistant_messages WHERE tenant_id = :tenant_id AND document_id = :document_id` (document) / `SELECT count(*) FROM assistant_messages WHERE tenant_id = :tenant_id AND owner_user_id = :subject` (subject) | 0 | `0024_assistant_messages` |
| PostgreSQL | `findings` | all columns | row delete through `runs -> jobs -> document_id` (`_run_output_spec`), and by the `ON DELETE CASCADE` from `runs`. Subject scope is refused (`scope_not_supported`) | `SELECT count(*) FROM findings f JOIN runs r ON r.tenant_id = f.tenant_id AND r.run_id = f.run_id JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id WHERE f.tenant_id = :tenant_id AND j.document_id = :document_id` | 0 | `0018_run_outputs` |
| PostgreSQL | `run_analyses` | all columns | row delete through `runs -> jobs -> document_id` (`_run_output_spec`), and by the `ON DELETE CASCADE` from `runs`. Subject scope is refused (`scope_not_supported`) | `SELECT count(*) FROM run_analyses a JOIN runs r ON r.tenant_id = a.tenant_id AND r.run_id = a.run_id JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id WHERE a.tenant_id = :tenant_id AND j.document_id = :document_id` | 0 | `0018_run_outputs` |
| PostgreSQL | `agui_event_journal` | all columns | row delete by cascade from the run, filtered by `tenant_id` + `run_id`; the rows hold no content, so deleting them is complete and there is nothing to anonymise in place. The table is append-only, so the delete runs with `docagent.subject_erasure` set for an erasure, or `docagent.retention_purge` for the sweep — see §"The two lawful exits". **Until `0014_lawful_delete_hatches` this row was false**: the trigger was an unconditional refusal and no setting opened it | `SELECT count(*) FROM agui_event_journal e JOIN runs r ON r.tenant_id = e.tenant_id AND r.run_id = e.run_id JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id WHERE e.tenant_id = :tenant_id AND (j.document_id = :document_id OR e.expires_at <= now())` | 0 | `0007_agui_event_journal` |
| PostgreSQL | `audit_log` | `actor_pseudonym`, `source_ip_prefix_hmac` | **not erased on request**: retained 12 months under the legal-obligation basis, stored as a pseudonym. Erasure breaks the link instead, by anonymising the `users` row that could resolve the hash. The subject is told this limit explicitly. | `SELECT count(*) FROM audit_log a WHERE a.tenant_id = :tenant_id AND (a.expires_at <= now() OR EXISTS (SELECT 1 FROM users u WHERE u.tenant_id = a.tenant_id AND u.audit_pseudonym = a.actor_pseudonym AND u.user_id = :user_id AND u.erased_at IS NOT NULL))` | 0 | `0006_audit_log` |
> **`LangGraph` / `langgraph.checkpoints` was removed from this register on 2026-12-03, not
> marked.** It had a row describing a 7-day duration for data nothing holds: no migration creates
> a checkpoint relation, nothing in `worker-agent` writes one, and its erasure proof counted
> `run_checkpoint_refs`, a table that does not exist. An erasure row for an absent store is the
> same defect class as a store with no row - it makes a purge reportable as clean when there was
> never anything to sweep. Removal rather than a "not provisioned" marker is the whole team's
> single resolution: `app/privacy/retention.py`, `app/privacy/stores.py` and
> `scripts/erasure-e2e-test.sh` each dropped it in the same wave, and `stores.py` is the canonical
> family list this register defers to. **When a checkpoint store is built it must arrive with its
> own rows here and in [`retention.md`](retention.md), in the same change.**
| Worker temp | OCR and agent scratch space | page images, intermediate text | destroy the job's scratch directory; the worker runs on a temporary filesystem so the backstop is the container's lifetime, not a sweep | `scripts/erasure-e2e-test.sh` counts files under `OCR_SCRATCH_DIR` matching the job marker | 0 | `0003_jobs_runs` |
| Tinyauth | account record and sessions | subject's login identity | delete the account and revoke every session; the `users` row is anonymised separately so author references survive | `scripts/erasure-e2e-test.sh` queries `TINYAUTH_DB_PATH` for the account and its sessions | 0 | `0001_tenancy` |
| Provider | provider-side copies | whatever the activated mode sent | mode A (local) holds nothing; mode C requests provider-side deletion; mode B **cannot** delete and the report states the provider's own retention instead of claiming erasure | provider deletion receipt, or the recorded retention statement for mode B | deletion confirmed, or retention stated — **never silently "erased"** | `0002_documents` |
| Object storage | export copies already delivered to a recipient (art. 19) | rendered exports | not ours to delete: each recipient of the export is **informed** of the erasure, and the notification is recorded against the request | `SELECT count(*) FROM rights_request_steps WHERE tenant_id = :tenant_id AND request_id = :request_id AND store = 'objects.exports' AND NOT (state = 'done' AND verified)` | 0 | `0002_documents` |
| Object storage | document, quarantine and Document IR objects | bytes | delete **every object version** under `documents.storage_key` and every `ir_storage_key`, quarantine included | `scripts/erasure-e2e-test.sh` issues a HEAD per known key and counts the responses that are not 404 | 0 | `0002_documents` |
| Object storage | export artefact objects | bytes at `exports/{tenant_id}/{run_id}/{export_id}/v{export_version}/export.{ext}` | delete **every version**, and revoke the link. Keys are immutable and a repeat export increments `export_version`, so each version is a separate object: deleting the newest leaves every earlier export of the same run fully readable. **Nothing records these keys** — `exports` and `export_links` are unbuilt (`db/README.md` §4, P1) and `reports.storage_key` is a different object — so they cannot be enumerated from a stored pointer and must be found by **prefix LIST** | `SELECT run_id FROM run_documents WHERE tenant_id = :tenant_id AND document_id = :document_id` for the run ids, then a LIST under `exports/{tenant_id}/{run_id}/` for each, then a HEAD per key returned; count the responses that are not 404 | 0 | `0011_run_documents` supplies the run ids; the key is minted in code by `export/manifest.py:artifact_key()` |
| Object storage | export manifest sidecar | `manifest.json` under the same `v{export_version}/` prefix as the artefact it describes | delete with its artefact. The sidecar is **not** safe to leave behind: it carries `requested_by_id`, the reviewer's pseudonymous id, and every source document id, version and content hash, so a surviving manifest is a readable record of who exported what about whom. Because it shares the `v{n}/` prefix, the LIST that finds the artefact finds it too — which is the reason to place it there rather than at a second key shape | the same prefix LIST as the row above: the count covers artefact and sidecar together, so neither can be reported erased without the other | 0 | `0011_run_documents` supplies the run ids; the key is `artifact_key(..., name=MANIFEST_NAME)` |
| Redis | cache entries | cached read results | delete by key prefix — **TTL alone is not erasure** | `SCAN MATCH docagent:{tenant_id}:*:{document_id}:*` counted | 0 keys | `0002_documents` |
| RabbitMQ | job queues and DLQ | job reference messages | drain or discard the referencing messages (references only, never content) | queue and dead-letter depth for the job reference | 0 | `0003_jobs_runs` |
| Qdrant | chunk collection *(optional, P2)* | vectors and chunk metadata | **real point deletion** filtered by `tenant_id` + `document_id` — never a soft flag | filtered point count for that filter | 0 | `0002_documents` |
| Logs / traces | telemetry | must never have contained content | nothing to erase; a hit is an incident, not a cleanup task | `scripts/log-leak-test.sh` searches for the canary planted in the test document | 0 matches | `0006_audit_log` |
| Backups | volume snapshots | whatever the scope covers | cannot be edited in place → **erasure replay on restore**, driven by the `erasure_register` rows whose `backup_replay_required` is true | `scripts/restore-drill.sh` replays the register over the restored copy and re-runs every query above | 0 for every query | `0002_documents` |

## The two lawful exits — and the one thing an erasure adapter must do

**Until `0014_lawful_delete_hatches`, art. 17 was structurally impossible in this schema.**
`documents → jobs → runs → run_events` is ON DELETE CASCADE, and `run_events_append_only()` was a
single unconditional `RAISE EXCEPTION`. A BEFORE trigger binds every role including the table
owner and a superuser, so **no document that had ever been processed could be erased by anyone**.
Reproduced on the live cluster:

```
DELETE FROM documents WHERE tenant_id = … AND document_id = 'doc-probe17';
ERROR:  run_events is append-only: DELETE is refused
```

This register asserted the opposite — the `agui_event_journal` row above said the delete "runs with
`docagent.retention_purge` set, the same lawful exit `audit_log` uses". That was written from
`0007`'s docstring rather than from the trigger body, and the docstring described a hatch nobody
had implemented. `audit_log` was the only correct one, because `0006` hand-wrote its trigger
instead of using the shared helper — and the helper was the broken one.

Two GUCs now open DELETE on the append-only tables, and they are **not interchangeable**. (Stated
as a list rather than a table: every markdown table in this file has its first column read as a
store-family name, by both `scripts/erasure-e2e-test.sh` and
`services/api/tests/unit/test_store_vocabulary.py`, so a table about anything else registers
stores that do not exist.)

- **`docagent.subject_erasure`** — opens `run_events` and `agui_event_journal`, with **no age
  bound**. Art. 17 outranks a retention ceiling: a document erased today must take its journal
  with it even though those rows are only days old. Bounding this one by age is precisely what
  made erasure impossible, so it must stay unbounded.
- **`docagent.retention_purge`** — opens `run_events`, `agui_event_journal`, `audit_log` and
  `erasure_register`, bounded by the row's own expiry wherever one exists.
  `agui_event_journal.expires_at`, `audit_log.expires_at` and `erasure_register`'s 36-month floor
  are each enforced inside the trigger, so a defect in the purge job cannot wipe a live journal.
  `run_events` has no expiry column and is given no hard-coded duration, because its 90 days is a
  ceiling owned by [`retention.md`](retention.md) rather than a floor to enforce here.

**What an erasure adapter must do, or it will be refused.** The hatch is deliberately narrow and
is not a default:

1. Set it **transaction-local** — `set_config('docagent.subject_erasure', 'on', true)` — in the
   same transaction as the delete. A hatch left ambient on a pooled connection would let the next
   borrower of that connection delete event history.
2. Set it **before** the `DELETE FROM documents`, because the cascade fires inside that statement.
3. Do not set it for anything but a verified erasure request. An ordinary API connection must
   never carry it; `ROLLBACK` or transaction end clears it.

An adapter that omits this is **refused, not silently skipped** — which is the correct failure:
the store reports unverified, the request stays open and access stays blocked. `UPDATE` has no
hatch at all on any of these tables, and must not acquire one: a journal that can be rewritten is
not evidence, and progress is corrected by appending an event.

**`erasure_register` is the deliberate exception.** It honours `retention_purge` only, never
`subject_erasure`, and only for a row whose `verified_at` is set and older than 36 months. A data
subject cannot erase the record that their own erasure was performed — that row is the proof the
request was answered, retained under the legal-obligation basis. Decided in
`0014_lawful_delete_hatches`, not inherited from the neighbouring trigger.

## Per-store erasure obligations

Erasing the source of truth is not erasure. Each store needs its own action and its own proof:

| Store | Erasure action | How it is verified |
| --- | --- | --- |
| PostgreSQL | row delete, or column anonymise where a foreign key must survive | `SELECT` by `tenant_id`+`document_id` returns 0 rows |
| Object storage | delete every object version, including quarantine and exports | object HEAD returns 404 for every known key |
| Redis | delete by key prefix; TTL alone is **not** erasure | `SCAN` for the key pattern returns nothing |
| RabbitMQ | drain or discard referencing messages; references only, never content | queue and DLQ depth for the reference is 0 |
| Qdrant | *(optional)* **real point deletion** by `tenant_id`+`document_id` — vectors are personal data | filtered count returns 0 |
| Worker temp | destroy the job's scratch space; temporary filesystem is the backstop | no file matches the job marker |
| Tinyauth | delete the account, revoke every session | account and sessions gone |
| Provider | mode A nothing held; mode C request deletion; mode B state the provider's retention | deletion receipt, or a recorded retention statement — never an unevidenced "erased" |
| Object storage | art. 19: inform each recipient; a delivered copy is not ours to delete | the notification is recorded against the request |
| Logs / traces | must never have contained content; a hit is an incident | `scripts/log-leak-test.sh` finds no canary |
| Backups | cannot be edited in place → **erasure replay on restore** | `scripts/restore-drill.sh` replays the register and verifies |

## Rules

- **Every store in the table above must appear**, including optional ones when enabled. A store
  added without a row is a P0 defect; `erasure-e2e-test.sh` enumerates this file so an omission
  fails the gate loudly instead of passing silently. Five families were missing until 2026-12-03
  — LangGraph, worker temp, Tinyauth, the provider and already-delivered export copies — and the
  gate did not catch it because the gate has never been run. The register is now cross-checked in
  the Python suite as well: `services/api/tests/unit/test_store_vocabulary.py`.
- The `Store` cell is a **bare store-family name**. `erasure-e2e-test.sh` normalises it with
  `tr 'A-Z' 'a-z' | tr -cd 'a-z'` and fails on a name its `STORE_ALIAS` cannot map, so a
  parenthetical note like `*(optional, P2)*` belongs in the next column, never in this one. The
  canonical family list, and the mapping to each store's runtime id, is
  `services/api/app/privacy/stores.py`.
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

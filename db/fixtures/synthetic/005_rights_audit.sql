-- Synthetic seed 005: one erasure request with a step per store, its proven register entries,
-- and a short audit trail. This is the fixture the end-to-end erasure test drives.
--
-- The request names a fictitious subject by keyed-hash placeholder; no contact point is stored.
BEGIN;

SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000a1';

INSERT INTO rights_requests (request_id, tenant_id, request_type, state, subject_user_id,
                             subject_reference, subject_contact_hmac, identity_verified,
                             identity_verified_at, received_at, closed_at, correlation_id,
                             created_by_role)
VALUES
  ('00000000-0000-4000-8000-000000009a01', '00000000-0000-4000-8000-0000000000a1',
   'erasure', 'in_progress', '00000000-0000-4000-8000-00000000a103',
   'ref-fictive-0001', decode(repeat('9a', 32), 'hex'), true,
   TIMESTAMPTZ '2026-03-01 10:05:00+00', TIMESTAMPTZ '2026-03-01 10:00:00+00', NULL,
   '00000000-0000-4000-8000-0000000e1005', 'tenant_admin');

-- One step per store. The unique (request, store, action) key is what makes "every store was
-- handled" provable rather than asserted. 'done' is only reachable with a zero-count proof.
INSERT INTO rights_request_steps (step_id, tenant_id, request_id, seq, store, target_table,
                                  action, state, verification_ref, verified, verified_at,
                                  verification_result_count, started_at, finished_at)
VALUES
  ('00000000-0000-4000-8000-000000009b01', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-000000009a01', 0, 'postgresql', 'users', 'anonymise', 'done',
   'erasure.md#0001_tenancy.users.email', true, TIMESTAMPTZ '2026-03-01 10:10:00+00', 0,
   TIMESTAMPTZ '2026-03-01 10:09:00+00', TIMESTAMPTZ '2026-03-01 10:10:00+00'),
  ('00000000-0000-4000-8000-000000009b02', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-000000009a01', 1, 'object_storage', 'documents', 'delete', 'done',
   'erasure.md#0002_documents.objects', true, TIMESTAMPTZ '2026-03-01 10:12:00+00', 0,
   TIMESTAMPTZ '2026-03-01 10:11:00+00', TIMESTAMPTZ '2026-03-01 10:12:00+00'),
  ('00000000-0000-4000-8000-000000009b03', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-000000009a01', 2, 'redis', NULL, 'delete', 'done',
   'erasure.md#0002_documents.redis', true, TIMESTAMPTZ '2026-03-01 10:12:30+00', 0,
   TIMESTAMPTZ '2026-03-01 10:12:10+00', TIMESTAMPTZ '2026-03-01 10:12:30+00'),
  ('00000000-0000-4000-8000-000000009b04', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-000000009a01', 3, 'rabbitmq', NULL, 'delete', 'done',
   'erasure.md#0003_jobs_runs.rabbitmq', true, TIMESTAMPTZ '2026-03-01 10:13:00+00', 0,
   TIMESTAMPTZ '2026-03-01 10:12:40+00', TIMESTAMPTZ '2026-03-01 10:13:00+00'),
  -- Qdrant is not enabled for this tenant: 'not_applicable', recorded rather than skipped.
  ('00000000-0000-4000-8000-000000009b05', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-000000009a01', 4, 'qdrant', NULL, 'delete', 'not_applicable',
   'erasure.md#0002_documents.qdrant', false, NULL, NULL, NULL,
   TIMESTAMPTZ '2026-03-01 10:13:10+00'),
  ('00000000-0000-4000-8000-000000009b06', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-000000009a01', 5, 'logs', NULL, 'delete', 'done',
   'erasure.md#0006_audit_log.logs', true, TIMESTAMPTZ '2026-03-01 10:14:00+00', 0,
   TIMESTAMPTZ '2026-03-01 10:13:40+00', TIMESTAMPTZ '2026-03-01 10:14:00+00'),
  -- Backups cannot be edited in place, so the step stays pending until the next restore drill
  -- replays the register. The request therefore stays open: fail closed, by design.
  ('00000000-0000-4000-8000-000000009b07', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-000000009a01', 6, 'backups', NULL, 'delete', 'pending',
   'erasure.md#0002_documents.backups', false, NULL, NULL, NULL, NULL);

INSERT INTO erasure_register (entry_id, tenant_id, request_id, store, target_table,
                              target_column, target_ref, action, executed_at, rows_affected,
                              verification_query, verification_ref,
                              verification_result_count, verified, verified_at,
                              backup_replay_required, correlation_id)
VALUES
  ('00000000-0000-4000-8000-000000009c01', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-000000009a01', 'postgresql', 'users', 'email',
   '00000000-0000-4000-8000-00000000a103', 'anonymise',
   TIMESTAMPTZ '2026-03-01 10:10:00+00', 1,
   'SELECT count(*) FROM users WHERE tenant_id = $1 AND user_id = $2 AND (full_name IS NOT NULL OR external_subject IS NOT NULL OR email NOT LIKE ''erased+%@invalid.local'')',
   'erasure.md#0001_tenancy.users.email', 0, true, TIMESTAMPTZ '2026-03-01 10:10:00+00',
   true, '00000000-0000-4000-8000-0000000e1005'),
  ('00000000-0000-4000-8000-000000009c02', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-000000009a01', 'object_storage', 'documents', 'storage_key',
   'alpha/2026/02/contrat-fictif-001.pdf', 'delete',
   TIMESTAMPTZ '2026-03-01 10:12:00+00', 2,
   'SELECT count(*) FROM documents WHERE tenant_id = $1 AND storage_key = $2',
   'erasure.md#0002_documents.objects', 0, true, TIMESTAMPTZ '2026-03-01 10:12:00+00',
   true, '00000000-0000-4000-8000-0000000e1005');

-- A short, representative audit trail: an allow, a deny with its reason, and the privacy action.
INSERT INTO audit_log (tenant_id, occurred_at, actor_kind, actor_pseudonym, actor_role, action,
                       outcome, decision_code, object_type, object_ref, object_version_no,
                       correlation_id, job_id, run_id, source_ip_prefix_hmac, client_class)
VALUES
  ('00000000-0000-4000-8000-0000000000a1', TIMESTAMPTZ '2026-02-01 09:00:00+00', 'user',
   decode(repeat('a2', 32), 'hex'), 'editor', 'document.upload', 'allow', NULL, 'document',
   '00000000-0000-4000-8000-0000000f0a01', NULL, '00000000-0000-4000-8000-0000000e1002',
   NULL, NULL, decode(repeat('e1', 32), 'hex'), 'web'),
  ('00000000-0000-4000-8000-0000000000a1', TIMESTAMPTZ '2026-02-02 11:00:00+00', 'user',
   decode(repeat('a3', 32), 'hex'), 'reader', 'document.read', 'deny', 'acl.sensitivity',
   'document', '00000000-0000-4000-8000-0000000f0a02', 1,
   '00000000-0000-4000-8000-0000000e1006', NULL, NULL, decode(repeat('e2', 32), 'hex'),
   'web'),
  ('00000000-0000-4000-8000-0000000000a1', TIMESTAMPTZ '2026-02-01 09:02:10+00', 'service',
   NULL, 'service', 'ocr.run.succeeded', 'allow', NULL, 'run',
   '00000000-0000-4000-8000-00000000e901', NULL, '00000000-0000-4000-8000-0000000e1002',
   '00000000-0000-4000-8000-00000000e101', '00000000-0000-4000-8000-00000000e901', NULL,
   'worker'),
  ('00000000-0000-4000-8000-0000000000a1', TIMESTAMPTZ '2026-03-01 10:10:00+00', 'user',
   decode(repeat('a1', 32), 'hex'), 'tenant_admin', 'rights.erasure.step_verified', 'allow',
   NULL, 'rights_request', '00000000-0000-4000-8000-000000009a01', NULL,
   '00000000-0000-4000-8000-0000000e1005', NULL, NULL, decode(repeat('e1', 32), 'hex'),
   'web');

COMMIT;

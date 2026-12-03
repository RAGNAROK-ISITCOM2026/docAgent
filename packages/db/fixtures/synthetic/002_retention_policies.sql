-- Synthetic seed 002: the retention policies that mirror db/schema/retention.md for tenant
-- ALPHA. Seeded before documents, because documents.retention_policy_id references them.
-- Synthetic configuration only; the durations match the register so the purge test is real.
BEGIN;

SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000a1';

INSERT INTO retention_policies (policy_id, tenant_id, policy_key, target_store, target_table,
                                target_column, legal_basis, purpose, duration_days,
                                clock_starts_at, end_of_life_action, introduced_by_revision)
VALUES
  ('00000000-0000-4000-8000-00000000c101', '00000000-0000-4000-8000-0000000000a1',
   'documents.default', 'postgresql', 'documents', NULL, 'contract',
   'Conservation du document pour la duree du contrat de traitement documentaire.',
   1095, 'created_at', 'delete', '0002_documents'),
  ('00000000-0000-4000-8000-00000000c102', '00000000-0000-4000-8000-0000000000a1',
   'users.identity', 'postgresql', 'users', 'email', 'contract',
   'Identification de l utilisateur pour l acces a la plateforme.',
   90, 'created_at', 'anonymise', '0001_tenancy'),
  ('00000000-0000-4000-8000-00000000c103', '00000000-0000-4000-8000-0000000000a1',
   'run_events.journal', 'postgresql', 'run_events', NULL, 'legitimate_interests',
   'Diagnostic operationnel des traitements, fenetre courte.',
   90, 'created_at', 'delete', '0003_jobs_runs'),
  ('00000000-0000-4000-8000-00000000c104', '00000000-0000-4000-8000-0000000000a1',
   'audit_log.security', 'postgresql', 'audit_log', NULL, 'legal_obligation',
   'Journal des acces conserve douze mois pour la securite et l audit.',
   365, 'created_at', 'delete', '0006_audit_log'),
  ('00000000-0000-4000-8000-00000000c105', '00000000-0000-4000-8000-0000000000a1',
   'objects.document_bytes', 'object_storage', 'documents', 'storage_key', 'contract',
   'Conservation des octets du document dans le stockage objet.',
   1095, 'created_at', 'delete', '0002_documents');

-- A proven sweep: state 'succeeded' is only reachable with verification_result_count = 0.
INSERT INTO retention_purge_runs (purge_run_id, tenant_id, policy_id, window_start, state,
                                  started_at, finished_at, rows_scanned, rows_purged,
                                  batch_size, verified, verified_at,
                                  verification_result_count, correlation_id)
VALUES
  ('00000000-0000-4000-8000-00000000d101', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-00000000c103', DATE '2026-01-01', 'succeeded',
   TIMESTAMPTZ '2026-01-01 02:00:00+00', TIMESTAMPTZ '2026-01-01 02:00:41+00',
   1240, 1240, 500, true, TIMESTAMPTZ '2026-01-01 02:00:42+00', 0,
   '00000000-0000-4000-8000-0000000e1001');

COMMIT;

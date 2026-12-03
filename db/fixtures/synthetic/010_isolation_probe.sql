-- Isolation probe: rows 1-11 of the matrix in db/schema/tenancy.md, as pure SQL.
-- Run as a non-owner role (docagent_api) against a database seeded with 001-005.
-- Every SELECT below must return 0. A non-zero result is a release blocker.
--
-- The probe acts as tenant BETA and already knows tenant ALPHA's identifiers: a leaked id,
-- not a guess, is the threat being tested.
\set ON_ERROR_STOP on
\set alpha '00000000-0000-4000-8000-0000000000a1'
\set beta  '00000000-0000-4000-8000-0000000000b1'
\set alpha_doc '00000000-0000-4000-8000-0000000f0a01'
\set alpha_user '00000000-0000-4000-8000-00000000a103'

BEGIN;
SET LOCAL docagent.tenant_id = :'beta';

-- 1. exact primary key, with the predicate
SELECT count(*) AS probe_01_pk_with_predicate
  FROM documents WHERE tenant_id = :'beta' AND document_id = :'alpha_doc';

-- 2. the forgotten-WHERE test: no tenant predicate at all. RLS alone must carry it.
SELECT count(*) AS probe_02_no_predicate FROM documents WHERE document_id = :'alpha_doc';

-- 8. join with no tenant predicate
SELECT count(*) AS probe_08_join
  FROM documents d JOIN document_blocks b ON b.document_id = d.document_id;

-- 9. the aggregate leak: a count or a max is already a disclosure
SELECT count(*) AS probe_09_rows, count(max_seen) AS probe_09_max
  FROM (SELECT max(updated_at) AS max_seen FROM documents) s WHERE s.max_seen IS NOT NULL;

-- 10. the boolean leak
SELECT count(*) AS probe_10_exists
  FROM (SELECT 1 WHERE EXISTS (SELECT 1 FROM users WHERE user_id = :'alpha_user')) s;

-- every tenant-scoped table, swept
SELECT count(*) AS probe_sweep_total FROM (
  SELECT 1 FROM tenants WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM users WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM memberships WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM documents WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM document_versions WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM document_blocks WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM jobs WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM runs WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM run_events WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM rights_requests WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM rights_request_steps WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM erasure_register WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM retention_policies WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM retention_purge_runs WHERE tenant_id = :'alpha'
  UNION ALL SELECT 1 FROM audit_log WHERE tenant_id = :'alpha'
) leaked;

ROLLBACK;

-- 3. the setting unset entirely
BEGIN;
SELECT count(*) AS probe_03_unset_setting FROM documents;
ROLLBACK;

-- 4. the setting empty: must deny, and must NOT raise on the uuid cast
BEGIN;
SET LOCAL docagent.tenant_id = '';
SELECT count(*) AS probe_04_empty_setting FROM documents;
ROLLBACK;

-- 5-7. writes that reach across the tenant boundary. Each must RAISE, so each is run in its
-- own transaction and the expected error class is noted. The harness asserts the failure.
--   5. WITH CHECK violation: insert ALPHA's tenant_id while bound to BETA
--      INSERT INTO documents (tenant_id, ...) VALUES (:'alpha', ...);          -> 42501
--   6. composite FK violation: a version for ALPHA's document under BETA
--      INSERT INTO document_versions (tenant_id, document_id, ...) VALUES (:'beta', :'alpha_doc', ...);  -> 23503
--   7. composite FK violation: a membership for ALPHA's user under BETA
--      INSERT INTO memberships (tenant_id, user_id, role) VALUES (:'beta', :'alpha_user', 'reader');     -> 23503

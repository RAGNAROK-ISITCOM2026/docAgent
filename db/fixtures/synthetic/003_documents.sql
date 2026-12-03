-- Synthetic seed 003: fictitious documents for tenant ALPHA, one per intake state, plus one
-- document for tenant BETA so every isolation probe has a non-empty "other side".
--
-- There is no real document here and no real content anywhere: PostgreSQL stores a pointer
-- and a hash, and these hashes are hand-written byte patterns, not hashes of anything.
BEGIN;

SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000a1';

INSERT INTO documents (document_id, tenant_id, owner_user_id, corpus_id, original_filename,
                       mime_type, byte_size, content_sha256, page_count, sensitivity,
                       lifecycle_state, quarantine_state,
                       av_scanned_at, av_verdict_code, legal_basis, purpose, rag_enabled,
                       current_version_no, storage_bucket, storage_key,
                       storage_object_version, retention_policy_id)
VALUES
  -- Clean, processable, Internal: the happy path.
  ('00000000-0000-4000-8000-0000000f0a01', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-00000000a102', 'corpus-main', 'contrat-fictif-001.pdf', 'application/pdf',
   204800, decode(repeat('11', 32), 'hex'), 3, 'internal', 'ready', 'clean',
   TIMESTAMPTZ '2026-02-01 09:00:00+00', 'av.clean', 'contract',
   'Analyse documentaire synthetique pour les tests.', false, 1,
   'docagent-documents', 'alpha/2026/02/contrat-fictif-001.pdf', 'v1',
   '00000000-0000-4000-8000-00000000c101'),
  -- Sensitive: a reader must not reach this one (matrix row 12).
  ('00000000-0000-4000-8000-0000000f0a02', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-00000000a102', 'corpus-hr', 'dossier-fictif-sensible.pdf', 'application/pdf',
   512000, decode(repeat('22', 32), 'hex'), 8, 'sensitive', 'ready', 'clean',
   TIMESTAMPTZ '2026-02-02 09:00:00+00', 'av.clean', 'legal_obligation',
   'Conservation reglementaire synthetique pour les tests.', false, 1,
   'docagent-documents', 'alpha/2026/02/dossier-fictif-sensible.pdf', 'v1',
   '00000000-0000-4000-8000-00000000c101'),
  -- Still quarantined and with no legal basis: is_processable must compute to false.
  ('00000000-0000-4000-8000-0000000f0a03', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-00000000a102', 'corpus-main', 'scan-fictif-en-quarantaine.pdf',
   'application/pdf', 102400, decode(repeat('33', 32), 'hex'), NULL, 'sensitive',
   'quarantined', 'quarantined', NULL, NULL, NULL, NULL, false, NULL,
   'docagent-quarantine', 'alpha/quarantine/scan-fictif-en-quarantaine.pdf', NULL, NULL);

INSERT INTO document_versions (tenant_id, document_id, version_no, version_id, status,
                               content_sha256, byte_size, page_count, ir_storage_key,
                               ir_sha256, created_by_user_id)
VALUES
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000f0a01', 1,
   '00000000-0000-4000-8000-000000f0a011', 'ready', decode(repeat('11', 32), 'hex'),
   204800, 3, 'alpha/ir/contrat-fictif-001/v1.json', decode(repeat('1a', 32), 'hex'),
   '00000000-0000-4000-8000-00000000a102'),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000f0a02', 1,
   '00000000-0000-4000-8000-000000f0a021', 'ready', decode(repeat('22', 32), 'hex'),
   512000, 8, 'alpha/ir/dossier-fictif-sensible/v1.json', decode(repeat('2a', 32), 'hex'),
   '00000000-0000-4000-8000-00000000a102');

-- Document IR index: geometry, provenance and hashes. No block text, by design.
INSERT INTO document_blocks (tenant_id, document_id, version_no, block_id, page_no,
                             block_index, block_type, bbox_x, bbox_y, bbox_w, bbox_h,
                             lang, char_count, content_sha256, ir_storage_key, ocr_engine,
                             ocr_engine_version, ocr_confidence, source_page_sha256)
VALUES
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000f0a01', 1,
   '00000000-0000-4000-8000-00000b10a001', 1, 0, 'heading',
   0.080000, 0.060000, 0.840000, 0.040000, 'fr', 42,
   decode(repeat('b1', 32), 'hex'), 'alpha/ir/contrat-fictif-001/v1.json#b0',
   'tesseract', '5.3.4', 0.981, decode(repeat('c1', 32), 'hex')),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000f0a01', 1,
   '00000000-0000-4000-8000-00000b10a002', 1, 1, 'paragraph',
   0.080000, 0.120000, 0.840000, 0.180000, 'fr', 860,
   decode(repeat('b2', 32), 'hex'), 'alpha/ir/contrat-fictif-001/v1.json#b1',
   'tesseract', '5.3.4', 0.944, decode(repeat('c1', 32), 'hex')),
  ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000f0a01', 1,
   '00000000-0000-4000-8000-00000b10a003', 2, 0, 'table',
   0.100000, 0.150000, 0.800000, 0.300000, 'fr', 310,
   decode(repeat('b3', 32), 'hex'), 'alpha/ir/contrat-fictif-001/v1.json#b2',
   'tesseract', '5.3.4', 0.872, decode(repeat('c2', 32), 'hex'));

SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000b1';

INSERT INTO documents (document_id, tenant_id, owner_user_id, corpus_id, original_filename,
                       mime_type, byte_size, content_sha256, page_count, sensitivity,
                       lifecycle_state, quarantine_state,
                       av_scanned_at, av_verdict_code, legal_basis, purpose, rag_enabled,
                       current_version_no, storage_bucket, storage_key)
VALUES
  ('00000000-0000-4000-8000-0000000f0b01', '00000000-0000-4000-8000-0000000000b1',
   '00000000-0000-4000-8000-00000000b101', 'corpus-main', 'note-fictive-beta.pdf',
   'application/pdf',
   51200, decode(repeat('44', 32), 'hex'), 1, 'internal', 'ready', 'clean',
   TIMESTAMPTZ '2026-02-03 09:00:00+00', 'av.clean', 'contract',
   'Document temoin du tenant BETA pour les tests d isolation.', false, NULL,
   'docagent-documents', 'beta/2026/02/note-fictive-beta.pdf');

COMMIT;

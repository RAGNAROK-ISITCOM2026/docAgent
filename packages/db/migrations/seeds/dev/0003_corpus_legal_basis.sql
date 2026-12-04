-- SYNTHETIC-FIXTURE: generated, no real personal data
--
-- The two rows that let the dev tenant actually deposit a document.
--
-- Depositing anything returned 409 `corpus_blocked`, and correctly so: CLAUDE.md section 4 says
-- "no legal basis and purpose -> corpus blocked", and the gate fires twice on the way in -
-- once because the corpus resolved to no document type, and once because no basis was
-- registered for that type. Both halves are configuration a tenant owes, not defects, so this
-- supplies them rather than loosening anything.
--
-- 1. corpus_document_types maps the corpus to a document type SERVER-SIDE. The uploader never
--    sends it: `legal_basis.CorpusDocumentTypePort`'s docstring is explicit that a GDPR control
--    must not take its input from the party it constrains.
-- 2. legal_basis_per_document_type records which art. 6 basis governs that type, and for which
--    purposes. The uploader quotes `basis_ref` ('lb-dev-contract'); the server checks it
--    resolves, within this tenant, to an active entry covering the purpose.
--
-- Basis is CONTRACT, not CONSENT, on purpose: consent would need `consent_proof_ref` to point at
-- a real consent record, and inventing one in a fixture would be exactly the unprovable consent
-- art. 7(1) rejects. The table's `legal_basis_consent_needs_proof` CHECK would refuse it anyway.
--
-- Purposes are the three a developer exercising the UI needs. `export` is included because the
-- export path is reachable from the workspace; `training`, `profiling`, `advertising` and the
-- rest of FORBIDDEN_PURPOSES are not in the permitted vocabulary and the table cannot store them.
--
-- Withdrawing this basis is the way to re-test the blocked path:
--   UPDATE legal_basis_per_document_type SET withdrawn_at = now()
--    WHERE tenant_id = '00000000-0000-4000-8000-00000000d001' AND basis_ref = 'lb-dev-contract';
-- The adapter reads per upload, so that takes effect on the very next deposit (art. 7(3)).
--
-- Re-runnable: ON CONFLICT DO NOTHING throughout.

BEGIN;

SET LOCAL "docagent.tenant_id" = '00000000-0000-4000-8000-00000000d001';

-- 'default' is the corpus `apps/web/lib/env.ts:defaultCorpusId()` sends, and the only one the
-- workspace deposits into today.
INSERT INTO corpus_document_types (tenant_id, corpus_id, document_type, active)
VALUES ('00000000-0000-4000-8000-00000000d001', 'default', 'synthetic_test_document', true)
ON CONFLICT DO NOTHING;

INSERT INTO legal_basis_per_document_type
       (tenant_id, document_type, basis_ref, basis, purposes, consent_proof_ref, art14_notice_ref)
VALUES ('00000000-0000-4000-8000-00000000d001',
        'synthetic_test_document',
        'lb-dev-contract',
        'contract',
        ARRAY['analysis', 'search', 'export'],
        -- NULL is correct for a non-consent basis; the CHECK only demands a proof for 'consent'.
        NULL,
        -- A pointer to where art. 14 information for people named inside the documents is
        -- published. Synthetic: these documents name no one.
        'notice-dev-synthetic')
ON CONFLICT DO NOTHING;

COMMIT;

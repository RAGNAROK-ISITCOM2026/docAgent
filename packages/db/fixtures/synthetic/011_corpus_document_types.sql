-- Synthetic seed 011: corpus -> document type for tenants ALPHA and BETA.
--
-- WHY THIS FIXTURE EXISTS. `privacy/legal_basis.resolve_document_type` resolves a corpus to the
-- document type whose art. 6 basis governs it, server-side, so a client cannot choose the basis
-- that gates its own upload. With `corpus_document_types` empty that resolution fails and EVERY
-- upload is correctly refused `corpus_blocked`. That refusal is the fail-closed rule working as
-- intended (CLAUDE.md section 4) and is NOT to be weakened; a local stack and the integration
-- suite simply need at least one configured corpus to be able to exercise the path at all.
--
-- THIS IS A FIXTURE, NEVER A PRODUCTION DEFAULT. Nothing here may be shipped, seeded into a
-- deployed environment, or treated as a sensible starting configuration. A real tenant's mapping
-- is a decision that tenant makes alongside its legal-basis register
-- (docs/compliance/04-legal-basis-register.md), and it is [NEEDS-SIGNOFF] there — registering a
-- document type here does NOT register a legal basis for it, and an upload still blocks until a
-- basis exists.
--
-- A seeded row is configuration, not personal data: a tenant id, an opaque corpus id and a
-- code-shaped document type. No filename, no document content, no person.
BEGIN;

SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000a1';

INSERT INTO corpus_document_types (tenant_id, corpus_id, document_type, configured_by_user_id,
                                   active)
VALUES
  -- The corpus the document fixtures upload into.
  ('00000000-0000-4000-8000-0000000000a1', 'corpus-main', 'invoice',
   '00000000-0000-4000-8000-00000000a101', true),
  ('00000000-0000-4000-8000-0000000000a1', 'corpus-hr', 'cv',
   '00000000-0000-4000-8000-00000000a101', true),
  -- Deliberately INACTIVE: the suite needs a corpus that resolves to a row and still blocks,
  -- so that "configured" and "permitted" cannot quietly collapse into the same test.
  ('00000000-0000-4000-8000-0000000000a1', 'corpus-retired', 'invoice',
   '00000000-0000-4000-8000-00000000a101', false);

COMMIT;

BEGIN;

SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000b1';

-- Tenant BETA maps the SAME corpus id to a DIFFERENT document type. The inter-tenant test
-- depends on this: resolving `corpus-main` must give BETA its own answer, never ALPHA's.
INSERT INTO corpus_document_types (tenant_id, corpus_id, document_type, active)
VALUES
  ('00000000-0000-4000-8000-0000000000b1', 'corpus-main', 'contract', true);

COMMIT;

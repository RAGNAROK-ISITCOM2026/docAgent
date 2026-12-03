-- Synthetic seed 001: two fictitious tenants, for the inter-tenant matrix in
-- db/schema/tenancy.md. Tenant ALPHA is the subject, tenant BETA is the attacker.
--
-- NOTHING HERE IS REAL. Identifiers are hand-written and obviously fake, contact points use
-- the RFC 2606 reserved domains .invalid / .example, and names are placeholders. Never replace
-- any value below with production data, filtered or not.
BEGIN;

-- Fixed uuids: version nibble 4, variant nibble 8, and a tail that reads as a label.
-- ALPHA = ...a1, BETA = ...b1.
INSERT INTO tenants (tenant_id, slug, tenant_name, status, data_region, rag_enabled,
                     default_sensitivity, max_document_bytes, max_pages_per_document,
                     max_concurrent_jobs)
VALUES
  ('00000000-0000-4000-8000-0000000000a1', 'tenant-alpha-fictif',
   'Tenant ALPHA (fictif - donnees synthetiques)', 'active', 'eu-west', false, 'sensitive',
   52428800, 200, 2),
  ('00000000-0000-4000-8000-0000000000b1', 'tenant-beta-fictif',
   'Tenant BETA (fictif - donnees synthetiques)', 'active', 'eu-west', false, 'sensitive',
   52428800, 200, 2);

-- Row-level security is FORCEd, so even the owner must bind the tenant before writing.
-- This is the same SET LOCAL the API issues; the seed exercises the mechanism on purpose.
SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000a1';

INSERT INTO users (user_id, tenant_id, external_subject, email, full_name, locale, status,
                   audit_pseudonym)
VALUES
  ('00000000-0000-4000-8000-00000000a101', '00000000-0000-4000-8000-0000000000a1',
   'idp-subject-alpha-admin', 'admin@alpha.invalid', 'Personne Fictive Un', 'fr-FR', 'active',
   decode(repeat('a1', 32), 'hex')),
  ('00000000-0000-4000-8000-00000000a102', '00000000-0000-4000-8000-0000000000a1',
   'idp-subject-alpha-editor', 'editor@alpha.invalid', 'Personne Fictive Deux', 'fr-FR',
   'active', decode(repeat('a2', 32), 'hex')),
  ('00000000-0000-4000-8000-00000000a103', '00000000-0000-4000-8000-0000000000a1',
   'idp-subject-alpha-reader', 'reader@alpha.invalid', 'Personne Fictive Trois', 'fr-FR',
   'active', decode(repeat('a3', 32), 'hex')),
  ('00000000-0000-4000-8000-00000000a104', '00000000-0000-4000-8000-0000000000a1',
   'idp-subject-alpha-auditor', 'auditor@alpha.invalid', NULL, 'fr-FR', 'active',
   decode(repeat('a4', 32), 'hex'));

INSERT INTO memberships (membership_id, tenant_id, user_id, role, granted_by_user_id)
VALUES
  ('00000000-0000-4000-8000-0000000a1001', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-00000000a101', 'tenant_admin', NULL),
  ('00000000-0000-4000-8000-0000000a1002', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-00000000a102', 'editor',
   '00000000-0000-4000-8000-00000000a101'),
  ('00000000-0000-4000-8000-0000000a1003', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-00000000a103', 'reader',
   '00000000-0000-4000-8000-00000000a101'),
  ('00000000-0000-4000-8000-0000000a1004', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-00000000a104', 'auditor',
   '00000000-0000-4000-8000-00000000a101');

SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000b1';

INSERT INTO users (user_id, tenant_id, external_subject, email, full_name, locale, status,
                   audit_pseudonym)
VALUES
  ('00000000-0000-4000-8000-00000000b101', '00000000-0000-4000-8000-0000000000b1',
   'idp-subject-beta-admin', 'admin@beta.invalid', 'Personne Fictive Quatre', 'fr-FR', 'active',
   decode(repeat('b1', 32), 'hex'));

INSERT INTO memberships (membership_id, tenant_id, user_id, role)
VALUES
  ('00000000-0000-4000-8000-0000000b1001', '00000000-0000-4000-8000-0000000000b1',
   '00000000-0000-4000-8000-00000000b101', 'tenant_admin');

COMMIT;

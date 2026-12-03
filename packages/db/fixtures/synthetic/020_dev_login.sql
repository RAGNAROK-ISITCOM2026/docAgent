-- Synthetic seed 020: binds the local dev login to tenant ALPHA.
--
-- Without this row the stack signs you in and then refuses everything. The API never trusts a
-- `Remote-Tenant` header; `_TENANTS_FOR_PRINCIPAL` in services/api/app/composition.py resolves
-- the tenant by joining `memberships` to `users ON users.external_subject = <Remote-User>`.
-- Tinyauth sends `DEV_LOGIN_USERNAME` as `Remote-User`, and seeds 001-011 only create
-- `idp-subject-*` principals for the inter-tenant matrix -- none of which is the dev login. The
-- result is a signed-in session where every tenant-scoped call answers 403
-- `no_tenant_membership` and the workspace renders "Action non autorisee".
--
-- `external_subject` below MUST equal `DEV_LOGIN_USERNAME` in infra/env/edge-auth.env.
-- The two roles mirror `DEV_REMOTE_GROUPS` (editor,reviewer), which the dev edge injects
-- because Tinyauth v3 has no group support. The API still re-checks every one of them.
--
-- NOTHING HERE IS REAL: the address uses the RFC 2606 reserved domain .invalid, and the name is
-- a placeholder. This file is for a developer workstation and must never run against the VPS.
BEGIN;

-- Row-level security is FORCEd, so even the owner binds the tenant before writing.
SET LOCAL docagent.tenant_id = '00000000-0000-4000-8000-0000000000a1';

-- Fixed uuid, same shape as the other seeds: version nibble 4, variant nibble 8, tail reading
-- as a label. ...de = "dev".
INSERT INTO users (user_id, tenant_id, external_subject, email, full_name, locale, status,
                   audit_pseudonym)
VALUES
  ('00000000-0000-4000-8000-0000000000de', '00000000-0000-4000-8000-0000000000a1',
   'docagent-dev', 'dev@alpha.invalid', 'Developpeur Local (fictif)', 'fr-FR', 'active',
   decode(repeat('de', 32), 'hex'))
ON CONFLICT (user_id) DO NOTHING;

INSERT INTO memberships (membership_id, tenant_id, user_id, role, granted_by_user_id)
VALUES
  ('00000000-0000-4000-8000-00000000de01', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-0000000000de', 'editor',
   '00000000-0000-4000-8000-00000000a101'),
  ('00000000-0000-4000-8000-00000000de02', '00000000-0000-4000-8000-0000000000a1',
   '00000000-0000-4000-8000-0000000000de', 'reviewer',
   '00000000-0000-4000-8000-00000000a101')
ON CONFLICT (membership_id) DO NOTHING;

COMMIT;

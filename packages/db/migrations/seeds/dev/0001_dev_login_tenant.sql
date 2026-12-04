-- SYNTHETIC-FIXTURE: generated, no real personal data
--
-- The one tenancy row set a developer login needs. Without it the whole authenticated surface
-- answers 403 reason_code=no_tenant_membership: the API resolves the tenant server-side from
-- the principal (composition._TENANTS_FOR_PRINCIPAL joins users.external_subject), never from
-- a header, so a principal with no membership row has no tenant and is refused. Correct, and
-- it means the stack cannot be exercised until these three rows exist.
--
-- external_subject MUST equal DEV_LOGIN_USERNAME in infra/env/edge-auth.env: that is the value
-- Tinyauth puts in Remote-User and therefore the value the join looks for. If a developer
-- changes one, they change both.
--
-- The roles match DEV_REMOTE_GROUPS / EDGE_DEV_REMOTE_GROUPS ('editor,reviewer'). A membership
-- row is the authorization input; the group header only says which of the principal's recorded
-- roles to act under. Granting a role here that is not in the header - or the reverse - leaves
-- the request authenticated and unable to do anything.
--
-- Column lists are the APPLIED schema (verified against the live database on 2026-12-04), not
-- the indicative ones scripts/seed-synthetic.sh --generate emits: that generator still writes
-- `tenants (id, name)` and `app_users`, which this schema has not had since 0001_tenancy.
--
-- Every value is synthetic. The email is a reserved RFC 2606 domain that cannot route, the
-- pseudonym is a digest of a literal with no subject behind it, and nothing here derives from a
-- real tenant, person or document.
--
-- Re-runnable: ON CONFLICT DO NOTHING throughout.

BEGIN;

-- tenants, users, memberships and acl_versions all carry FORCE ROW LEVEL SECURITY with a policy
-- keyed on this GUC. Set it so the seed is correct under RLS rather than correct only because
-- the connecting role happens to bypass it.
SET LOCAL "docagent.tenant_id" = '00000000-0000-4000-8000-00000000d001';

INSERT INTO tenants (tenant_id, slug, tenant_name, data_region, rag_enabled)
VALUES ('00000000-0000-4000-8000-00000000d001',
        'docagent-dev',
        'SYNTHETIC Tenant Fictif - developer box',
        'eu-west',
        false)
ON CONFLICT DO NOTHING;

INSERT INTO users (user_id, tenant_id, external_subject, email, full_name, audit_pseudonym)
VALUES ('00000000-0000-4000-8000-00000000e001',
        '00000000-0000-4000-8000-00000000d001',
        -- = DEV_LOGIN_USERNAME. No '@': core.identity refuses a principal containing one.
        'docagent-dev',
        'synthetic-dev-login@example.invalid',
        'SYNTHETIC Utilisateur Fictif',
        -- users_pseudonym_is_hmac demands exactly 32 octets. A digest of a literal: there is no
        -- subject to pseudonymise, which is the point of a synthetic fixture.
        sha256('SYNTHETIC-dev-login-no-subject'::bytea))
ON CONFLICT DO NOTHING;

-- Two rows, not one: memberships has no unique constraint on (tenant, user, role), so each role
-- is its own grant and each is revocable on its own.
INSERT INTO memberships (tenant_id, user_id, role)
VALUES ('00000000-0000-4000-8000-00000000d001', '00000000-0000-4000-8000-00000000e001', 'editor'),
       ('00000000-0000-4000-8000-00000000d001', '00000000-0000-4000-8000-00000000e001', 'reviewer')
ON CONFLICT DO NOTHING;

-- policy.acl.evaluate compares a record's acl_version snapshot against this value, so a tenant
-- with no row here denies every grant as stale.
INSERT INTO acl_versions (tenant_id, version)
VALUES ('00000000-0000-4000-8000-00000000d001', 1)
ON CONFLICT DO NOTHING;

COMMIT;

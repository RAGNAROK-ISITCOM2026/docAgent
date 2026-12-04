-- SYNTHETIC-FIXTURE: generated, no real personal data
--
-- tenant_admin for the two developer identities, so the Administration surface is reachable.
--
-- The role that actually decides is the one in `Remote-Groups`, which on this box the nginx
-- edge injects from EDGE_DEV_REMOTE_GROUPS (apps/edge-auth/nginx/nginx.conf, the
-- $effective_remote_groups map). This file does NOT grant the capability - it records the
-- grant, so the membership table and the asserted header agree about who is an administrator.
-- Leaving them to disagree is how an audit later says one thing and the running system another.
--
-- `tenant_admin`, not `platform_admin`: CLAUDE.md section 2 keeps platform_admin out of tenant
-- content by default, and `app/policy/permissions.py` puts PRIVACY_REQUEST_OPEN/READ,
-- PROVIDER_ADMIN, QUOTA_ADMIN and ACL_ADMIN on tenant_admin. The admin page's own copy says a
-- platform operator "y est également refusé, à dessein".
--
-- DELETE THIS, and the tenant_admin entry in EDGE_DEV_REMOTE_GROUPS, before any deployment.
-- A real group source decides roles there; this pair exists only so a developer can open the
-- surface on a box whose entire dataset is synthetic.

BEGIN;

SET LOCAL "docagent.tenant_id" = '00000000-0000-4000-8000-00000000d001';

INSERT INTO memberships (tenant_id, user_id, role)
VALUES ('00000000-0000-4000-8000-00000000d001', '00000000-0000-4000-8000-00000000e001', 'tenant_admin'),
       ('00000000-0000-4000-8000-00000000d001', '00000000-0000-4000-8000-00000000e002', 'tenant_admin')
ON CONFLICT DO NOTHING;

COMMIT;

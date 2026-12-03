"""Connecting roles for the three app group roles, so row-level security stops being inert.

Purpose:
  Make the database half of tenant isolation actually apply. Everything it is built from was
  already correct and entirely unreachable. Measured against the live cluster:

      docagent          super=t  bypassrls=t  canlogin=t    <- api AND workers connect as this
      docagent_api      f f f
      docagent_worker   f f f
      docagent_auditor  f f f
      memberships into the app roles: 0
      tables with RLS ENABLED and FORCED: 25 of 25

  25 tables with a byte-correct deny-by-default policy, 75 exact grants including the asymmetry
  that matters most - `run_claims`, `run_documents` and `document_acl` are SELECT-only for the
  worker - and every bit of it bypassed, because a superuser holding `bypassrls` ignores both
  policies and grants, and the three group roles cannot log in at all. A role that cannot be
  connected as is a role whose privileges are documentation.

  Verified by execution that the machinery works as soon as a real role is assumed (`SET ROLE`):
  `docagent_worker` INSERT/UPDATE/DELETE on all three tables -> `permission denied`; SELECT ->
  allowed; `docagent_api` with no `docagent.tenant_id` bound -> 0 rows, deny by default. So this
  revision does not fix the policies or the grants. It supplies the only missing piece, which is
  something to connect as.

  **No secret is created here, by design.** Each connecting role is created with LOGIN and no
  password, so it cannot authenticate until an operator configures one out of band. That is
  deliberate and it fails closed: an unconfigured deployment cannot connect, rather than
  connecting with a default. `db/queries/pool.md` section 5 is the specification being
  implemented - separate connecting roles inheriting one group each, their secrets held in the
  environment and read by name at runtime, never in a file in this repository.

  **What this revision CANNOT do, and why it is an operator action.** The role the application
  connects as today is a superuser holding `bypassrls`. While that remains true, none of the
  below takes effect, because a superuser ignores policies and grants whatever groups it belongs
  to. Removing that attribute cannot happen here, for two structural reasons:

    1. This migration *runs as* that role. A role may drop its own superuser attribute, but it
       needs that attribute to create roles and alter the schema - so the chain would break at
       the next DDL statement, in this revision or a later one.
    2. If it is the only superuser in the cluster, dropping the attribute is irreversible from
       inside: nothing remaining can grant it back. That is a lockout, not a migration.

  So it belongs to the operator, and the procedure is written out in `db/queries/pool.md`
  section 5a. Until it is performed, the in-statement `tenant_id` predicate remains the only
  isolation control that actually holds - which is why `composition.py` writes that predicate out
  even where it looks redundant, and why that was the right call.

Tables and columns:
  None. No table, column, index or constraint is created, altered or dropped. This revision
  changes role attributes and role membership only:
    - creates docagent_api_login, docagent_worker_login, docagent_auditor_login
      (LOGIN, INHERIT, NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE, NOREPLICATION, and no
      password, so authentication is impossible until an operator configures one)
    - grants each connecting role membership in exactly one group role
    - re-asserts NOSUPERUSER and NOBYPASSRLS on the three group roles, idempotently

Personal data:
  NO. A role name is an operational identifier for a service, not a person: these are the
  database identities of the api, the worker and the auditor processes. Nothing about a data
  subject is created, stored or referenced, and no table is touched, so no store is added and no
  retention or erasure row is owed. What this revision exists for is nonetheless a privacy
  control: row-level security is what stops one tenant's rows reaching another tenant's query,
  and as deployed it does nothing.

Retention:
  Not applicable to a role: a role is configuration with no rows and no clock, and it lives as
  long as the deployment does. Stated rather than left blank because the gate rightly refuses an
  empty declaration. No data category is introduced, so no duration changes and no row in
  db/schema/retention.md moves. Role *persistence* is the property that matters instead, and it
  is unchanged from 0001_tenancy: roles are cluster-wide, survive a database drop, and are
  therefore created idempotently rather than assumed absent.

Erasure:
  Nothing to erase, for the same reason: no row, no store, no subject. A connecting role is
  removed by `downgrade()`, and the group roles are deliberately NOT dropped, exactly as
  0001_tenancy leaves them - dropping a role that still holds grants elsewhere in the cluster
  would fail, or strip privileges from objects this chain does not own. No row in
  db/schema/erasure.md moves. The direction of effect is worth naming: this revision makes
  erasure *verifiable* rather than changing what is erased, because a verification query run as
  a superuser proves nothing about what a tenant's own role can still reach.

Tenant isolation:
  This revision is entirely about tenant isolation, and it is the half that was missing. The
  policies from 0001-0012 are enabled and FORCEd on all 25 tables and deny by default on
  `docagent.tenant_id`; the grants are least-privilege per table with no role holding ALL. What
  was absent was any identity for which those policies are evaluated: a superuser with
  `bypassrls` is exempt from both. After this revision there are three non-superuser,
  non-bypassrls identities to connect as, one per service, each inheriting exactly one group.
  The in-statement `tenant_id` predicate stays primary and is unaffected - defence in depth
  needs both halves, and this restores the second.
  **The isolation is not yet in force.** It takes effect only once a connecting role is
  configured and the superuser attribute is removed from the role the services use today. That
  is the operator step above, and nothing here should be read as claiming it is done.

Expand/contract phase:
  Expand, and inert until adopted. The roles and memberships are additive; no existing
  connection, privilege or policy changes behaviour when this applies, because nothing connects
  as the new roles until a deployment is reconfigured to do so. The chain can therefore be
  applied well ahead of the infrastructure change, which is the point - the database side can be
  reviewed and verified before any connection string moves.

Rollback plan:
  `downgrade()` revokes the memberships and drops the three connecting roles. It restores no
  superuser attribute to anything, because it removes none. Reversible, with one real
  consequence: a deployment already reconfigured to connect as a dropped role loses its
  connection immediately, so roll back only after moving those deployments back to the previous
  role. `DROP ROLE` fails rather than cascading if the role still owns an object or holds a grant
  this chain does not know about - the safe direction, and it should be investigated rather than
  forced, because it means something outside this chain was granted to the role.
"""

from __future__ import annotations

from alembic import op
from tenancy_rls import ROLE_API, ROLE_AUDITOR, ROLE_WORKER

revision = "0013_app_role_login"
down_revision = "0012_payload_ref_bound"
branch_labels = None
depends_on = None

# One connecting role per group role. The mapping is one-to-one on purpose: a single connecting
# role inheriting two groups would hold the union of their privileges, dissolving the
# worker/api asymmetry that `run_documents`, `run_claims` and `document_acl` depend on.
CONNECTING_ROLES: tuple[tuple[str, str], ...] = (
    (f"{ROLE_API}_login", ROLE_API),
    (f"{ROLE_WORKER}_login", ROLE_WORKER),
    (f"{ROLE_AUDITOR}_login", ROLE_AUDITOR),
)

# Attributes every connecting role must carry. NOSUPERUSER and NOBYPASSRLS are the two that make
# row-level security apply at all; the rest keep the role from holding capabilities it has no use
# for. INHERIT is required for the group's table grants to reach the session automatically. No
# password is set here, because a secret in committed DDL is a secret in version control.
LOGIN_ATTRIBUTES = "LOGIN INHERIT NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"


def upgrade() -> None:
    for connecting_role, group_role in CONNECTING_ROLES:
        # Idempotent: roles are cluster-wide and survive a database drop, so a re-run against a
        # cluster that already carries them must not fail. Same reasoning as 0001_tenancy.
        op.execute(
            f"""
            DO $$
            BEGIN
              IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{connecting_role}') THEN
                CREATE ROLE {connecting_role} {LOGIN_ATTRIBUTES};
              END IF;
            END $$;
            """
        )
        # Re-asserted even on a freshly created role: a cluster where an operator previously made
        # this role by hand may have given it more than intended, and the entire point of the
        # revision is that these two attributes are not optional.
        op.execute(f"ALTER ROLE {connecting_role} NOSUPERUSER NOBYPASSRLS")
        op.execute(f"GRANT {group_role} TO {connecting_role}")

    for _, group_role in CONNECTING_ROLES:
        # The group roles are created NOLOGIN by `create_app_roles()`, but nothing had ever
        # asserted they are also not exempt from the policies they exist to be filtered by.
        op.execute(f"ALTER ROLE {group_role} NOSUPERUSER NOBYPASSRLS")


def downgrade() -> None:
    for connecting_role, group_role in CONNECTING_ROLES:
        op.execute(f"REVOKE {group_role} FROM {connecting_role}")
        # No CASCADE: a role that still owns an object must surface as an error rather than have
        # its privileges silently stripped from objects this chain does not own.
        op.execute(
            f"""
            DO $$
            BEGIN
              IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{connecting_role}') THEN
                DROP ROLE {connecting_role};
              END IF;
            END $$;
            """
        )

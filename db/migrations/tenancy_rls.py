"""Shared DDL helpers: tenant row-level security and least-privilege grants.

Isolation in DocAgent is defence in depth and both layers are real DDL, not documentation:

1. The application predicate (``db/queries/acl.md``) is the PRIMARY control, because it is the
   only layer that can express the ACL and role dimension (reviewer vs reader vs auditor) and
   because it is reviewed per read path.
2. Row-level security is the BACKSTOP, because a forgotten ``WHERE tenant_id = :tenant_id``
   must not be able to return another tenant's row. It is FORCEd so even the table owner is
   subject to it.
3. Composite foreign keys make a cross-tenant parent reference structurally impossible, so no
   runtime check is needed for the join path at all.

The policy reads ``docagent.tenant_id``, set per transaction by the API and the workers. When
the setting is absent or empty the predicate evaluates to NULL, the row is denied, and the
query returns nothing: fail closed. A platform-wide job therefore iterates tenant by tenant
instead of reading across tenants in one statement.
"""

from __future__ import annotations

from alembic import op

# Non-login group roles. The connecting roles are granted these; no password is ever in DDL.
ROLE_API = "docagent_api"
ROLE_WORKER = "docagent_worker"
ROLE_AUDITOR = "docagent_auditor"
ALL_ROLES = (ROLE_API, ROLE_WORKER, ROLE_AUDITOR)

# NULLIF guards the empty string, which would raise on the uuid cast instead of denying.
_TENANT_GUC = "nullif(current_setting('docagent.tenant_id', true), '')::uuid"


def create_app_roles() -> None:
    """Create the non-login group roles, idempotently. No LOGIN, no password, no secret."""
    for role in ALL_ROLES:
        op.execute(
            f"""
            DO $$
            BEGIN
              IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
                CREATE ROLE {role} NOLOGIN NOINHERIT;
              END IF;
            END $$;
            """
        )


def enable_tenant_rls(table: str, tenant_column: str = "tenant_id") -> None:
    """Enable and FORCE row-level security, with one deny-by-default tenant policy."""
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY {table}_tenant_isolation ON {table}
          USING ({tenant_column} = {_TENANT_GUC})
          WITH CHECK ({tenant_column} = {_TENANT_GUC})
        """
    )


def drop_tenant_rls(table: str) -> None:
    op.execute(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}")
    op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


def grant(table: str, role: str, privileges: str) -> None:
    """Least privilege, stated per table. No role ever receives ALL."""
    op.execute(f"GRANT {privileges} ON {table} TO {role}")


def append_only(table: str, key_column: str) -> None:
    """Make a journal append-only: no UPDATE, no DELETE, for any role including the owner."""
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {table}_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION '{table} is append-only: % is refused', TG_OP
            USING ERRCODE = 'restrict_violation';
        END $$;
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER {table}_no_mutation
          BEFORE UPDATE OR DELETE ON {table}
          FOR EACH ROW EXECUTE FUNCTION {table}_append_only()
        """
    )
    for role in ALL_ROLES:
        op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON {table} FROM {role}")
    # key_column is named so the rollback plan can identify rows without reading them.
    op.execute(f"COMMENT ON COLUMN {table}.{key_column} IS 'append-only journal key'")


def drop_append_only(table: str) -> None:
    op.execute(f"DROP TRIGGER IF EXISTS {table}_no_mutation ON {table}")
    op.execute(f"DROP FUNCTION IF EXISTS {table}_append_only()")

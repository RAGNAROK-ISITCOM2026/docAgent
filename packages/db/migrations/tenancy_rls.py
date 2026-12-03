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

# The role that runs the retention purge and the subject erasure, and therefore the only one that
# may DELETE directly from an append-only journal or from `erasure_register`. Named rather than
# spelled `ROLE_API` at each site so the two privileges cannot drift apart, and so the question
# "which unit erases?" has one answer in this file instead of three.
#
# It is the **api** unit because that is where the code runs: `app/privacy/purge_job.py`,
# `purge_stores.py`, `erasure_stores.py` and `erasure_queue.py`. If that ever moves to a
# dedicated privacy unit with its own role, this constant is the single line to change.
ROLE_PURGE_AND_ERASURE = ROLE_API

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


# The two lawful exits from an append-only journal. Both are read with `current_setting(…, true)`
# so an unset GUC is NULL instead of an error, and both are meant to be set **transaction-local**
# (`set_config(…, true)`) by the job that needs them: a hatch left ambient on a pooled connection
# would let the next borrower of that connection delete history.
GUC_RETENTION_PURGE = "docagent.retention_purge"
GUC_SUBJECT_ERASURE = "docagent.subject_erasure"


def append_only(table: str, key_column: str, expiry_column: str | None = None) -> None:
    """Make a journal append-only but still **erasable**: no UPDATE ever, DELETE only lawfully.

    The original form raised unconditionally for both UPDATE and DELETE, which made art. 17
    impossible rather than merely awkward: `documents -> jobs -> runs -> run_events` is ON DELETE
    CASCADE, so deleting any document that had ever been processed reached this trigger, and the
    trigger refuses **every role, including the table owner**. Measured before the fix:

        DELETE FROM documents WHERE … -> ERROR: run_events is append-only: DELETE is refused

    `0007_agui_event_journal`'s own docstring already described the correct behaviour - "erasure
    runs with docagent.retention_purge set, the same lawful exit audit_log uses" - so the design
    was right and the DDL never matched it. `audit_log_immutable` (0006) is the shape adopted here.

    Two hatches rather than one, because they are not the same obligation:

    - `docagent.subject_erasure` removes a row **at any age**. Art. 17 outranks a retention
      ceiling: a document erased today must take its journal with it even though those rows are
      only days old. Bounding this one by age is what made erasure impossible to begin with.
    - `docagent.retention_purge` removes a row that has reached end of life. Where the table has
      an in-row expiry, that is enforced here too, so a defect in the purge cannot wipe a live
      journal; `expiry_column` is how a caller opts into that second bound.

    `expiry_column` is optional rather than defaulted on purpose: `run_events` has no expiry
    column, and hard-coding its 90 days into a trigger would create a second source of truth that
    would drift from `db/schema/retention.md` without anything noticing. A journal with no expiry
    column gets the GUC requirement without the age bound, and the duration stays the purge job's
    business. Adding an `expires_at` to `run_events` would let this be tightened; until then the
    asymmetry is stated rather than hidden.

    UPDATE keeps no hatch at all. A journal that can be rewritten is not evidence, and nothing
    legitimate needs to rewrite one: progress is corrected by appending a new event, never by
    editing an old one.
    """
    refresh_append_only_guard(table, expiry_column=expiry_column)
    op.execute(
        f"""
        CREATE TRIGGER {table}_no_mutation
          BEFORE UPDATE OR DELETE ON {table}
          FOR EACH ROW EXECUTE FUNCTION {table}_append_only()
        """
    )
    # key_column is named so the rollback plan can identify rows without reading them.
    op.execute(f"COMMENT ON COLUMN {table}.{key_column} IS 'append-only journal key'")


def refresh_append_only_guard(table: str, expiry_column: str | None = None) -> None:
    """Emit the guard function and its grants, without touching the trigger.

    Split out of `append_only()` so a repair revision can re-apply the **identical** body to a
    database that was already stamped with the broken one. `CREATE OR REPLACE FUNCTION` replaces
    the body in place and the existing trigger keeps pointing at the same name, so no trigger is
    dropped or recreated. Two copies of this SQL - one in the helper for fresh databases and one
    in the repair revision - is exactly the drift that produced the original defect, so there is
    only one copy and both callers use it.
    """
    expiry_guard = ""
    if expiry_column is not None:
        expiry_guard = f"""
          IF OLD.{expiry_column} > now() THEN
            RAISE EXCEPTION '{table} row is still inside its retention window'
              USING ERRCODE = 'restrict_violation';
          END IF;"""

    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {table}_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP <> 'DELETE' THEN
            RAISE EXCEPTION '{table} is append-only: % is refused', TG_OP
              USING ERRCODE = 'restrict_violation';
          END IF;
          -- Art. 17 first, and with no age test: erasure outranks the retention ceiling.
          IF coalesce(current_setting('{GUC_SUBJECT_ERASURE}', true), 'off') = 'on' THEN
            RETURN OLD;
          END IF;
          IF coalesce(current_setting('{GUC_RETENTION_PURGE}', true), 'off') <> 'on' THEN
            RAISE EXCEPTION
              '{table} rows are removable only by the retention purge or a subject erasure'
              USING ERRCODE = 'restrict_violation';
          END IF;{expiry_guard}
          RETURN OLD;
        END $$;
        """
    )
    for role in ALL_ROLES:
        op.execute(f"REVOKE UPDATE, TRUNCATE ON {table} FROM {role}")
        # DELETE goes to the role that actually runs the purge and the erasure, and to no other.
        #
        # This granted it to `ROLE_WORKER` and revoked it from `ROLE_API`, which is backwards and
        # would have produced a third distinct cause of "erasure does not work" - after the
        # missing trigger hatch and the wrong GUC, and indistinguishable from either at the
        # symptom. The purge and the erasure execute in the **api** deployment unit:
        # `app/privacy/purge_job.py`, `purge_stores.py`, `erasure_stores.py` and
        # `erasure_queue.py`, wired from the api composition root. `worker-agent` holds no
        # database connection at all, by the single-writer decision in its own
        # `orchestrator/README.md`, so granting it DELETE on a journal widened a role that cannot
        # use it while disarming the one that must.
        #
        # The cascade from `documents` is unaffected either way - PostgreSQL performs a
        # foreign-key action as the referencing table's owner, not as the deleting role - which is
        # exactly why this line only decides the *direct* DELETE a purge issues, and why getting
        # it wrong stayed invisible to the cascade proof.
        #
        # The trigger remains the real control; this is the second lock. `ROLE_AUDITOR` never
        # receives it: an auditor reads history and may not remove it.
        if role == ROLE_PURGE_AND_ERASURE:
            op.execute(f"GRANT DELETE ON {table} TO {role}")
        else:
            op.execute(f"REVOKE DELETE ON {table} FROM {role}")


def drop_append_only(table: str) -> None:
    op.execute(f"DROP TRIGGER IF EXISTS {table}_no_mutation ON {table}")
    op.execute(f"DROP FUNCTION IF EXISTS {table}_append_only()")

"""audit_log: append-only security journal with pseudonymised identities, 12-month retention.

Purpose:
  Record who did what to which object, with the outcome of the access decision, so an access
  can be reconstructed for security and audit without ever storing who a person is or what a
  document says. This is the only long-lived journal in the schema: run_events is operational
  and short-lived, audit_log is evidence.

Tables and columns:
  audit_log(audit_id identity, tenant_id FK tenants, occurred_at, expires_at (generated),
    actor_kind, actor_pseudonym, actor_role, action, outcome, decision_code, object_type,
    object_ref, object_version_no, correlation_id, job_id, run_id, source_ip_prefix_hmac,
    client_class, api_version)
  Trigger audit_log_immutable: refuses every UPDATE, and refuses a row removal unless the
  session is a retention purge AND the row is already past expires_at.

Personal data:
  YES, in pseudonymised form only. actor_pseudonym is the keyed hash carried by
  users.audit_pseudonym, so an actor is re-identifiable by a tenant that still holds the user
  row and by nobody else. source_ip_prefix_hmac is a keyed hash of the truncated network
  prefix, kept because an access journal that cannot distinguish origins is not an access
  journal; the raw origin is never stored. object_ref is a tenant-scoped row identifier.
  There is no identity value, no name, no contact point, no document text and no free-text
  message anywhere in this table: action, outcome and decision_code are constrained to code
  shapes precisely so that no caller can smuggle content into evidence.

Retention:
  Every column of audit_log: 12 months, clock starts at occurred_at, end-of-life action
  delete. The duration is materialised in the row as the generated column expires_at, and the
  immutability trigger refuses to remove a row before it, so the policy cannot be shortened by
  a caller nor extended by forgetting to purge. actor_pseudonym therefore outlives an erased
  user by up to 12 months by design, under the legal-obligation basis of keeping a security
  journal; it is a hash, and the user row that could resolve it is already anonymised. Rows
  are in db/schema/retention.md citing 0006_audit_log.

Erasure:
  Not erased on subject request before expiry: a security journal is retained under the
  legal-obligation basis, which is a lawful limit on the right to erasure, and the stored
  value is a pseudonym rather than an identity. What erasure does is break the link - the
  matching users row is anonymised by 0001_tenancy's action and its audit_pseudonym is removed
  at the same 12-month horizon - after which no row in any active store can resolve the hash.
  Verification: the count of audit_log rows past expires_at must be 0, and the count of
  audit_log rows whose actor_pseudonym still resolves to a users row for the erased subject
  must be 0. Queries are in db/schema/erasure.md citing 0006_audit_log, and the subject is
  told this limit explicitly rather than being told "erased".

Tenant isolation:
  tenant_id is NOT NULL and the primary key leads with it, so there is no index on this table
  that offers a cross-tenant scan path. The foreign key to tenants is ON DELETE RESTRICT, not
  CASCADE: evidence must not disappear because a tenant row was removed, so closing a tenant
  sets its status instead. There is deliberately NO foreign key to users, because the journal
  has to survive the anonymisation of the actor it names - which is why the actor is stored as
  a pseudonym and not as a user reference. Row-level security is enabled and FORCEd with the
  deny-by-default docagent.tenant_id policy, so an auditor reads one tenant at a time and a
  query that forgets the predicate of db/queries/acl.md returns nothing; that predicate stays
  primary because reading audit_log additionally requires the auditor or tenant_admin role,
  which RLS cannot express.

Expand/contract phase:
  expand - new table only.

Rollback plan:
  NOT reversible once a single access has been recorded: removing audit_log destroys evidence
  that cannot be reconstructed from any other store, and the immutability trigger exists to
  make that difficult on purpose. downgrade() therefore refuses while rows exist. The
  authoritative path for an unwanted change here is a compensating forward migration; if the
  table must genuinely be rebuilt, export it to the encrypted evidence archive
  (infra/backup/), apply the forward migration, and record the gap in the audit coverage with
  its exact time window, because an unexplained gap in an access journal is itself an
  incident.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from idshape import enforce_correlation_ids, enforce_ids
from tenancy_rls import (
    ROLE_API,
    ROLE_AUDITOR,
    ROLE_WORKER,
    drop_tenant_rls,
    enable_tenant_rls,
    grant,
)

revision = "0006_audit_log"
down_revision = "0005_retention"
branch_labels = None
depends_on = None

ACTOR_KINDS = ("user", "service", "system")
OUTCOMES = ("allow", "deny", "error")
OBJECT_TYPES = (
    "tenant",
    "user",
    "membership",
    "document",
    "document_version",
    "document_block",
    "job",
    "run",
    "export",
    "rights_request",
    "retention_policy",
    "provider",
    "session",
)
ROLE_NAMES = (
    "platform_admin",
    "tenant_admin",
    "editor",
    "reviewer",
    "reader",
    "auditor",
    "service",
)
CODE_SHAPE = "^[a-z0-9_.]{1,64}$"

RETENTION_DAYS = 365


def upgrade() -> None:
    op.create_table(
        "audit_log",
        sa.Column(
            "audit_id", sa.BigInteger(), sa.Identity(always=True), nullable=False
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        # The 12-month policy lives in the row, so the purge cannot drift from the register.
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            sa.Computed(
                # Pinned to UTC for the same reason as rights_requests.due_at: a generated
                # column must be IMMUTABLE, and `timestamptz + interval` is only STABLE.
                f"((occurred_at at time zone 'UTC' + interval '{RETENTION_DAYS} days')"
                " at time zone 'UTC')",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        # Keyed hash of the actor, matching users.audit_pseudonym. Never a name or a contact.
        sa.Column("actor_pseudonym", sa.LargeBinary(), nullable=True),
        sa.Column("actor_role", sa.Text(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("decision_code", sa.Text(), nullable=True),
        sa.Column("object_type", sa.Text(), nullable=False),
        sa.Column("object_ref", sa.Text(), nullable=True),
        sa.Column("object_version_no", sa.Integer(), nullable=True),
        sa.Column("correlation_id", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("run_id", sa.Text(), nullable=True),
        # Keyed hash of the truncated network prefix. The raw origin is never stored.
        sa.Column("source_ip_prefix_hmac", sa.LargeBinary(), nullable=True),
        sa.Column("client_class", sa.Text(), nullable=True),
        sa.Column("api_version", sa.Text(), nullable=False, server_default="v1"),
        sa.PrimaryKeyConstraint("tenant_id", "audit_id", name="audit_log_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="audit_log_tenant_fk",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "actor_kind in " + str(ACTOR_KINDS), name="audit_log_actor_kind_known"
        ),
        sa.CheckConstraint(
            "outcome in " + str(OUTCOMES), name="audit_log_outcome_known"
        ),
        sa.CheckConstraint(
            "object_type in " + str(OBJECT_TYPES), name="audit_log_object_type_known"
        ),
        sa.CheckConstraint(
            "actor_role is null or actor_role in " + str(ROLE_NAMES),
            name="audit_log_role_known",
        ),
        # Codes, not messages: this is what keeps content out of the evidence table.
        sa.CheckConstraint(
            "action ~ '" + CODE_SHAPE + "'", name="audit_log_action_is_code"
        ),
        sa.CheckConstraint(
            "decision_code is null or decision_code ~ '" + CODE_SHAPE + "'",
            name="audit_log_decision_is_code",
        ),
        sa.CheckConstraint(
            "client_class is null or client_class in ('web', 'api', 'worker', 'cli', 'unknown')",
            name="audit_log_client_class_known",
        ),
        sa.CheckConstraint(
            "api_version ~ '^v[0-9]{1,3}$'", name="audit_log_api_version_shape"
        ),
        sa.CheckConstraint(
            "actor_pseudonym is null or octet_length(actor_pseudonym) = 32",
            name="audit_log_actor_is_hmac",
        ),
        sa.CheckConstraint(
            "source_ip_prefix_hmac is null or octet_length(source_ip_prefix_hmac) = 32",
            name="audit_log_origin_is_hmac",
        ),
        # A human action must name its actor; only 'system' may be anonymous.
        sa.CheckConstraint(
            "actor_kind <> 'user' or actor_pseudonym is not null",
            name="audit_log_user_action_has_actor",
        ),
        # A refusal is only useful if it says which rule refused.
        sa.CheckConstraint(
            "outcome <> 'deny' or decision_code is not null",
            name="audit_log_deny_has_reason",
        ),
        sa.CheckConstraint(
            "object_version_no is null or object_version_no >= 1",
            name="audit_log_version_positive",
        ),
    )
    # Access path: the tenant's audit trail, newest first - Privacy Center and auditor view.
    op.create_index(
        "audit_log_tenant_time_idx",
        "audit_log",
        ["tenant_id", sa.text("occurred_at desc")],
    )
    # Access path: everything that touched one object.
    op.create_index(
        "audit_log_object_idx",
        "audit_log",
        ["tenant_id", "object_type", "object_ref", sa.text("occurred_at desc")],
        postgresql_where=sa.text("object_ref is not null"),
    )
    # Access path: reconstruct one request end to end across services.
    op.create_index(
        "audit_log_correlation_idx", "audit_log", ["tenant_id", "correlation_id"]
    )
    # Access path: refusal review - a small slice, so a partial index stays cheap on 1 GB.
    op.create_index(
        "audit_log_denied_idx",
        "audit_log",
        ["tenant_id", sa.text("occurred_at desc")],
        postgresql_where=sa.text("outcome in ('deny', 'error')"),
    )
    # Access path: the 12-month purge sweep.
    op.create_index("audit_log_expiry_idx", "audit_log", ["tenant_id", "expires_at"])
    # Access path: trace an actor's accesses during an investigation, within one tenant.
    op.create_index(
        "audit_log_actor_idx",
        "audit_log",
        ["tenant_id", "actor_pseudonym", sa.text("occurred_at desc")],
        postgresql_where=sa.text("actor_pseudonym is not null"),
    )


    # ADR 0019: these columns hold opaque prefixed ids, so their shape is a CHECK
    # rather than a uuid type. See db/migrations/idshape.py.
    enforce_ids("audit_log", "object_ref", "job_id", "run_id")
    enforce_correlation_ids("audit_log", "correlation_id")

    enable_tenant_rls("audit_log")

    # Immutable evidence with exactly one lawful exit: the retention purge, and only after the
    # row's own expiry. An early removal is refused even for the table owner, so the 12-month
    # duration is enforced by the database rather than trusted to the sweeper.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_log_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'UPDATE' THEN
            RAISE EXCEPTION 'audit_log is append-only: UPDATE is refused'
              USING ERRCODE = 'restrict_violation';
          END IF;
          IF coalesce(current_setting('docagent.retention_purge', true), 'off') <> 'on' THEN
            RAISE EXCEPTION 'audit_log rows are removable only by the retention purge'
              USING ERRCODE = 'restrict_violation';
          END IF;
          IF OLD.expires_at > now() THEN
            RAISE EXCEPTION 'audit_log row is still within its 12-month retention'
              USING ERRCODE = 'restrict_violation';
          END IF;
          RETURN OLD;
        END $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_log_immutable
          BEFORE UPDATE OR DELETE ON audit_log
          FOR EACH ROW EXECUTE FUNCTION audit_log_immutable()
        """
    )

    # Least privilege: the api appends, the auditor reads, the worker appends and runs the
    # expiry purge. No role may UPDATE, and only the worker may remove an expired row.
    grant("audit_log", ROLE_API, "SELECT, INSERT")
    grant("audit_log", ROLE_WORKER, "SELECT, INSERT, DELETE")
    grant("audit_log", ROLE_AUDITOR, "SELECT")
    for role in (ROLE_API, ROLE_WORKER, ROLE_AUDITOR):
        op.execute(f"REVOKE UPDATE, TRUNCATE ON audit_log FROM {role}")
    op.execute(f"REVOKE DELETE ON audit_log FROM {ROLE_API}")
    op.execute(f"REVOKE DELETE ON audit_log FROM {ROLE_AUDITOR}")

    op.execute(
        "COMMENT ON TABLE audit_log IS "
        "'Append-only access journal. Pseudonymised actors, coded actions, 12-month retention "
        "enforced by the audit_log_immutable trigger. No identity value, no content.'"
    )


def downgrade() -> None:
    # Policies off first: FORCE row-level security also applies to the owner, so the evidence
    # check below would see an empty table and wrongly allow the change.
    drop_tenant_rls("audit_log")
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM audit_log LIMIT 1) THEN
            RAISE EXCEPTION 'downgrade refused: audit evidence exists. Use the rollback plan '
              'in the 0006_audit_log docstring.'
              USING ERRCODE = 'restrict_violation';
          END IF;
        END $$;
        """
    )
    op.execute("DROP TRIGGER IF EXISTS audit_log_immutable ON audit_log")
    op.execute("DROP FUNCTION IF EXISTS audit_log_immutable()")
    op.drop_table("audit_log")
